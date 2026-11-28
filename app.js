(() => {
  "use strict";

  globalThis.__TTRS_BOOT_OK = false;
  globalThis.__TTRS_BOOT_ERROR = null;

  const STORAGE_KEY = "table-tennis-robot-studio";
  const LIVE_TUNING_STORAGE_KEY = "table-tennis-robot-studio-live-tuning";
  const TRAINING_PROGRESS_STORAGE_KEY = "table-tennis-robot-studio-training-progress-v1";
  const DEVELOPER_SETTINGS_STORAGE_KEY = "table-tennis-robot-studio-developer-v1";
  const SCHEMA_VERSION = 1;
  // Trajectory launch coordinates come from the fixed measured pivot chain.
  const ROBOT_GEOMETRY_REFERENCE = "base-back-pivots-v1";
  const SURFACE_WIDTH = 2600;
  const SURFACE_HEIGHT = 1800;
  const MIN_GRAPH_ZOOM = 0.45;
  const MAX_GRAPH_ZOOM = 2.2;
  const NODE_WIDTH = 226;
  const MIN_NODE_Y = 24;
  const MAX_TRANSITIONS = 1200;
  // Keep traversal look-ahead bounded. Normal hardware playback streams one record
  // at a time; the nine-record limit remains useful for bounded previews.
  const NOVA_SEQUENCE_RECORD_LIMIT = 9;
  // Combo mode stores the exact finite shot count in one byte on verified Nova
  // firmware. Longer finite sessions are split only at this protocol boundary.
  const NOVA_STREAM_COMBO_LIMIT = 255;
  const GRAPH_CENTER_X = SURFACE_WIDTH / 2;
  const nodeHeightCache = new Map();

  const $ = (id) => document.getElementById(id);
  const RobotGeometry = globalThis.RobotGeometry;
  const GuidedCalibration = globalThis.GuidedCalibration;
  const LaunchModel = globalThis.NovaLaunchModel;
  const DrillAdjustments = globalThis.DrillAdjustments;
  const PoseCalibration = globalThis.PoseCalibration;
  const ShotVariation = globalThis.ShotVariation;
  const TableBounce = globalThis.TableBounce;
  const AdaptiveTiming = globalThis.AdaptiveTiming;
  const CameraExtrinsicCalibration = globalThis.CameraExtrinsicCalibration;
  const DeveloperShotAnalysis = globalThis.DeveloperShotAnalysis;
  const els = {
    playBtn: $("playBtn"),
    playIcon: $("playIcon"),
    playText: $("playText"),
    runStatus: $("runStatus"),
    robotConnectBtn: $("robotConnectBtn"),
    robotStatusBtn: $("robotStatusBtn"),
    robotStatusText: $("robotStatusText"),
    fullscreenBtn: $("fullscreenBtn"),
    calibrationBtn: $("calibrationBtn"),
    importBtn: $("importBtn"),
    exportBtn: $("exportBtn"),
    importInput: $("importInput"),
    previewBtn: $("previewBtn"),
    newDrillBtn: $("newDrillBtn"),
    duplicateDrillBtn: $("duplicateDrillBtn"),
    deleteDrillBtn: $("deleteDrillBtn"),
    libraryStatus: $("libraryStatus"),
    drillList: $("drillList"),
    trainingLibraryTab: $("trainingLibraryTab"),
    builtInLibraryTab: $("builtInLibraryTab"),
    myDrillsLibraryTab: $("myDrillsLibraryTab"),
    trainingPanel: $("trainingPanel"),
    libraryBrowserPanel: $("libraryBrowserPanel"),
    libraryEyebrow: $("libraryEyebrow"),
    libraryTitle: $("libraryTitle"),
    librarySubtitle: $("librarySubtitle"),
    libraryBreadcrumb: $("libraryBreadcrumb"),
    librarySearchInput: $("librarySearchInput"),
    newFolderBtn: $("newFolderBtn"),
    renameFolderBtn: $("renameFolderBtn"),
    deleteFolderBtn: $("deleteFolderBtn"),
    copyBuiltInBtn: $("copyBuiltInBtn"),
    moveDrillBtn: $("moveDrillBtn"),
    folderDialog: $("folderDialog"),
    folderDialogTitle: $("folderDialogTitle"),
    folderNameInput: $("folderNameInput"),
    folderSaveBtn: $("folderSaveBtn"),
    moveDrillDialog: $("moveDrillDialog"),
    moveDrillFolderSelect: $("moveDrillFolderSelect"),
    moveDrillSaveBtn: $("moveDrillSaveBtn"),
    drillNameInput: $("drillNameInput"),
    addShotBtn: $("addShotBtn"),
    addServeBtn: $("addServeBtn"),
    addRandomBtn: $("addRandomBtn"),
    addDrillNodeBtn: $("addDrillNodeBtn"),
    addCounterBtn: $("addCounterBtn"),
    deleteSelectionBtn: $("deleteSelectionBtn"),
    fitBtn: $("fitBtn"),
    statusBadge: $("statusBadge"),
    validationList: $("validationList"),
    activeDrillTitle: $("activeDrillTitle"),
    modeText: $("modeText"),
    liveTuningSummary: $("liveTuningSummary"),
    graphViewport: $("graphViewport"),
    graphSurface: $("graphSurface"),
    graphWorld: $("graphWorld"),
    zoomIndicator: $("zoomIndicator"),
    edgeLayer: $("edgeLayer"),
    nodeLayer: $("nodeLayer"),
    emptyHint: $("emptyHint"),
    inspectorContent: $("inspectorContent"),
    calibrationDialog: $("calibrationDialog"),
    closeCalibrationBtn: $("closeCalibrationBtn"),
    calibrationPoseTab: $("calibrationPoseTab"),
    calibrationTableTab: $("calibrationTableTab"),
    calibrationPosePanel: $("calibrationPosePanel"),
    calibrationTablePanel: $("calibrationTablePanel"),
    calibrationGuidedTab: $("calibrationGuidedTab"),
    calibrationGuidedPanel: $("calibrationGuidedPanel"),
    guidedResetPlanBtn: $("guidedResetPlanBtn"),
    guidedPlacementTable: $("guidedPlacementTable"),
    guidedPlacementGround: $("guidedPlacementGround"),
    guidedPlacementHelp: $("guidedPlacementHelp"),
    guidedDistanceReference: $("guidedDistanceReference"),
    guidedReferenceHint: $("guidedReferenceHint"),
    guidedNozzleXLabel: $("guidedNozzleXLabel"),
    guidedNozzleXInput: $("guidedNozzleXInput"),
    guidedMeasurementOffsetInput: $("guidedMeasurementOffsetInput"),
    guidedNozzleXHint: $("guidedNozzleXHint"),
    guidedTableHeightField: $("guidedTableHeightField"),
    guidedTableHeightInput: $("guidedTableHeightInput"),
    guidedRepeatCountInput: $("guidedRepeatCountInput"),
    guidedElevationMinInput: $("guidedElevationMinInput"),
    guidedElevationMaxInput: $("guidedElevationMaxInput"),
    guidedElevationCountInput: $("guidedElevationCountInput"),
    guidedSpeedMinInput: $("guidedSpeedMinInput"),
    guidedSpeedMaxInput: $("guidedSpeedMaxInput"),
    guidedSpeedCountInput: $("guidedSpeedCountInput"),
    guidedSpeedMinHint: $("guidedSpeedMinHint"),
    guidedSpeedMaxHint: $("guidedSpeedMaxHint"),
    guidedShotCountBadge: $("guidedShotCountBadge"),
    guidedBuildPlanBtn: $("guidedBuildPlanBtn"),
    guidedProgressText: $("guidedProgressText"),
    guidedCurrentElevation: $("guidedCurrentElevation"),
    guidedCurrentSpeed: $("guidedCurrentSpeed"),
    guidedCurrentSpeedMps: $("guidedCurrentSpeedMps"),
    guidedFeedBtn: $("guidedFeedBtn"),
    guidedFeedStatus: $("guidedFeedStatus"),
    guidedDistanceLabel: $("guidedDistanceLabel"),
    guidedDistanceInput: $("guidedDistanceInput"),
    guidedNetHeightField: $("guidedNetHeightField"),
    guidedNetHeightInput: $("guidedNetHeightInput"),
    guidedSaveNextBtn: $("guidedSaveNextBtn"),
    guidedPreviousBtn: $("guidedPreviousBtn"),
    guidedNextBtn: $("guidedNextBtn"),
    guidedMeasurementBody: $("guidedMeasurementBody"),
    guidedMeasurementSummary: $("guidedMeasurementSummary"),
    guidedExportMeasurementsBtn: $("guidedExportMeasurementsBtn"),
    guidedComputeBtn: $("guidedComputeBtn"),
    guidedComputeHelp: $("guidedComputeHelp"),
    guidedComputeStatus: $("guidedComputeStatus"),
    guidedFitBadge: $("guidedFitBadge"),
    guidedResults: $("guidedResults"),
    poseSvg: $("poseSvg"),
    poseLandingSummary: $("poseLandingSummary"),
    poseCalibrationDialog: $("poseCalibrationDialog"),
    poseCalibrationTitle: $("poseCalibrationTitle"),
    closePoseCalibrationBtn: $("closePoseCalibrationBtn"),
    cancelPoseCalibrationBtn: $("cancelPoseCalibrationBtn"),
    savePoseCalibrationBtn: $("savePoseCalibrationBtn"),
    poseCalibrationTableSvg: $("poseCalibrationTableSvg"),
    poseCalibrationSideSvg: $("poseCalibrationSideSvg"),
    poseTopViewBtn: $("poseTopViewBtn"),
    poseSideViewBtn: $("poseSideViewBtn"),
    poseCalibrationGuide: $("poseCalibrationGuide"),
    poseCalibrationConfidence: $("poseCalibrationConfidence"),
    placementChoiceDialog: $("placementChoiceDialog"),
    closePlacementChoiceBtn: $("closePlacementChoiceBtn"),
    rotationTypeInput: $("rotationTypeInput"),
    gravityInput: $("gravityInput"),
    ballMassInput: $("ballMassInput"),
    airTemperatureInput: $("airTemperatureInput"),
    airPressureInput: $("airPressureInput"),
    windXInput: $("windXInput"),
    windYInput: $("windYInput"),
    windZInput: $("windZInput"),
    dragScaleInput: $("dragScaleInput"),
    magnusScaleInput: $("magnusScaleInput"),
    airGasConstantInput: $("airGasConstantInput"),
    sutherlandMu0Input: $("sutherlandMu0Input"),
    sutherlandT0Input: $("sutherlandT0Input"),
    sutherlandSInput: $("sutherlandSInput"),
    physicsReadouts: $("physicsReadouts"),
    aeroCoefficientTables: $("aeroCoefficientTables"),
    aeroDiagnostics: $("aeroDiagnostics"),
    resetPhysicsBtn: $("resetPhysicsBtn"),
    timeStepInput: $("timeStepInput"),
    maxFlightInput: $("maxFlightInput"),
    rawAtZeroSpeedInput: $("rawAtZeroSpeedInput"),
    rawPerSpeedInput: $("rawPerSpeedInput"),
    rawDeltaPerSpinInput: $("rawDeltaPerSpinInput"),
    upDownAtZeroInput: $("upDownAtZeroInput"),
    upDownPerDegreeInput: $("upDownPerDegreeInput"),
    yawPerPlacementInput: $("yawPerPlacementInput"),
    linearSpeedModelReadout: $("linearSpeedModelReadout"),
    novaScaleTableBody: $("novaScaleTableBody"),
    resetSpinsightBtn: $("resetSpinsightBtn"),
    testSpeedInput: $("testSpeedInput"),
    testSpinInput: $("testSpinInput"),
    testElevationInput: $("testElevationInput"),
    testAimInput: $("testAimInput"),
    simulateTestShotBtn: $("simulateTestShotBtn"),
    testShotConnectionState: $("testShotConnectionState"),
    testShotWireSummary: $("testShotWireSummary"),
    calibrationSideTrajectory: $("calibrationSideTrajectory"),
    tableLengthInput: $("tableLengthInput"),
    tableWidthInput: $("tableWidthInput"),
    netHeightInput: $("netHeightInput"),
    ballDiameterInput: $("ballDiameterInput"),
    resetRegulationBtn: $("resetRegulationBtn"),
    tableDimensionSvg: $("tableDimensionSvg"),
    robotDialog: $("robotDialog"),
    closeRobotDialogBtn: $("closeRobotDialogBtn"),
    robotDialogConnection: $("robotDialogConnection"),
    robotDialogDevice: $("robotDialogDevice"),
    robotDialogSerial: $("robotDialogSerial"),
    robotDialogState: $("robotDialogState"),
    robotBrowserNotice: $("robotBrowserNotice"),
    robotDialogContext: $("robotDialogContext"),
    robotDialogConnectBtn: $("robotDialogConnectBtn"),
    robotRefreshStatusBtn: $("robotRefreshStatusBtn"),
    robotDisconnectBtn: $("robotDisconnectBtn"),
    robotCopyLogBtn: $("robotCopyLogBtn"),
    robotLog: $("robotLog"),
    resetLiveTuningBtn: $("resetLiveTuningBtn"),
    previewDialog: $("previewDialog"),
    closePreviewBtn: $("closePreviewBtn"),
    previewLimitInput: $("previewLimitInput"),
    rerunPreviewBtn: $("rerunPreviewBtn"),
    previewStats: $("previewStats"),
    previewList: $("previewList"),
    previewStopReason: $("previewStopReason"),
    confirmDialog: $("confirmDialog"),
    confirmTitle: $("confirmTitle"),
    confirmText: $("confirmText"),
    confirmActionBtn: $("confirmActionBtn"),
    toast: $("toast"),
    topBackBtn: $("topBackBtn"),
    topbarContext: $("topbarContext"),
    libraryScreen: $("libraryScreen"),
    runScreen: $("runScreen"),
    editorScreen: $("editorScreen"),
    robotScreen: $("robotScreen"),
    runBackBtn: $("runBackBtn"),
    editorBackBtn: $("editorBackBtn"),
    robotBackBtn: $("robotBackBtn"),
    runDrillTitle: $("runDrillTitle"),
    runDrillDescription: $("runDrillDescription"),
    runLandingPreview: $("runLandingPreview"),
    runPreviewPages: $("runPreviewPages"),
    runPreviewPreviousBtn: $("runPreviewPreviousBtn"),
    runPreviewNextBtn: $("runPreviewNextBtn"),
    runDrillMenuBtn: $("runDrillMenuBtn"),
    runEditDrillBtn: $("runEditDrillBtn"),
    runRobotSetup: $("runRobotSetup"),
    runPoseStatus: $("runPoseStatus"),
    runTrainingCard: $("runTrainingCard"),
    updateRobotPoseBtn: $("updateRobotPoseBtn"),
    saveEffectiveDrillBtn: $("saveEffectiveDrillBtn"),
    editorRunBtn: $("editorRunBtn"),
    drillDetailsBtn: $("drillDetailsBtn"),
    editorAutosaveText: $("editorAutosaveText"),
    inspectorBackBtn: $("inspectorBackBtn"),
    inspectorDeleteBtn: $("inspectorDeleteBtn"),
    inspectorNameField: $("inspectorNameField"),
    addNodeMenuBtn: $("addNodeMenuBtn"),
    addNodeDialog: $("addNodeDialog"),
    closeAddNodeDialogBtn: $("closeAddNodeDialogBtn"),
    addNodeChoicePanel: $("addNodeChoicePanel"),
    addNodeConfigPanel: $("addNodeConfigPanel"),
    addNodeDialogTitle: $("addNodeDialogTitle"),
    addNodeDialogSubtitle: $("addNodeDialogSubtitle"),
    drillDetailsDialog: $("drillDetailsDialog"),
    closeDrillDetailsBtn: $("closeDrillDetailsBtn"),
    drillDescriptionInput: $("drillDescriptionInput"),
    drillTagsInput: $("drillTagsInput"),
    drillRobotXInput: $("drillRobotXInput"),
    drillRobotYInput: $("drillRobotYInput"),
    drillRobotYawInput: $("drillRobotYawInput"),
    drillDetailsReadonlyNote: $("drillDetailsReadonlyNote"),
    libraryMoreBtn: $("libraryMoreBtn"),
    libraryAdvancedActions: $("libraryAdvancedActions"),
    robotPageDot: $("robotPageDot"),
    robotPageConnection: $("robotPageConnection"),
    robotPageDevice: $("robotPageDevice"),
    robotDiagnosticsBtn: $("robotDiagnosticsBtn"),
    robotSettingsShortcutBtn: $("robotSettingsShortcutBtn"),
    robotIdleStopInput: $("robotIdleStopInput"),
    robotIdleStopStatus: $("robotIdleStopStatus"),
    robotIdleDisconnectInput: $("robotIdleDisconnectInput"),
    robotIdleStatus: $("robotIdleStatus"),
    developerMenuBtn: $("developerMenuBtn"),
    developerScreen: $("developerScreen"),
    developerBackBtn: $("developerBackBtn"),
    developerAnalyzeShotBtn: $("developerAnalyzeShotBtn"),
    developerDatasetBtn: $("developerDatasetBtn"),
    developerModeInput: $("developerModeInput"),
    androidAppDownloadCard: $("androidAppDownloadCard"),
    androidAppDownloadBtn: $("androidAppDownloadBtn"),
    developerRetentionOptions: $("developerRetentionOptions"),
    developerRetainLogsInput: $("developerRetainLogsInput"),
    developerRetainVideoInput: $("developerRetainVideoInput"),
    developerRetainImagesInput: $("developerRetainImagesInput"),
    developerCaptureAudioInput: $("developerCaptureAudioInput"),
    developerClearArtifactsBtn: $("developerClearArtifactsBtn"),
    developerStorageStatus: $("developerStorageStatus"),
    shotAnalysisDialog: $("shotAnalysisDialog"),
    closeShotAnalysisBtn: $("closeShotAnalysisBtn"),
    shotAnalysisPlayBtn: $("shotAnalysisPlayBtn"),
    shotAnalysisPlayIcon: $("shotAnalysisPlayIcon"),
    shotAnalysisPlayText: $("shotAnalysisPlayText"),
    shotAnalysisPlaybackStatus: $("shotAnalysisPlaybackStatus"),
    shotAnalysisVideo: $("shotAnalysisVideo"),
    shotAnalysisOverlay: $("shotAnalysisOverlay"),
    shotAnalysisCameraEmpty: $("shotAnalysisCameraEmpty"),
    shotAnalysisCameraStatus: $("shotAnalysisCameraStatus"),
    shotAnalysisSwitchCameraBtn: $("shotAnalysisSwitchCameraBtn"),
    shotCameraDistanceInput: $("shotCameraDistanceInput"),
    shotCameraDistanceOutput: $("shotCameraDistanceOutput"),
    shotCameraHeightInput: $("shotCameraHeightInput"),
    shotCameraHeightOutput: $("shotCameraHeightOutput"),
    shotCameraPitchInput: $("shotCameraPitchInput"),
    shotCameraPitchOutput: $("shotCameraPitchOutput"),
    shotAnalysisRecordBtn: $("shotAnalysisRecordBtn"),
    shotAnalysisSnapshotBtn: $("shotAnalysisSnapshotBtn"),
    shotAnalysisBackgroundBtn: $("shotAnalysisBackgroundBtn"),
    shotAnalysisAutoCalibrateBtn: $("shotAnalysisAutoCalibrateBtn"),
    shotAnalysisMarkTableBtn: $("shotAnalysisMarkTableBtn"),
    shotAnalysisResetTableBtn: $("shotAnalysisResetTableBtn"),
    shotAnalysisCameraSide: $("shotAnalysisCameraSide"),
    shotAnalysisLandmarkPrompt: $("shotAnalysisLandmarkPrompt"),
    shotCalibrationProgress: $("shotCalibrationProgress"),
    shotCalibrationProgressTitle: $("shotCalibrationProgressTitle"),
    shotCalibrationProgressValue: $("shotCalibrationProgressValue"),
    shotCalibrationProgressBar: $("shotCalibrationProgressBar"),
    shotCalibrationProgressDetail: $("shotCalibrationProgressDetail"),
    shotCalibrationResult: $("shotCalibrationResult"),
    shotAnalysisShowProjectionInput: $("shotAnalysisShowProjectionInput"),
    shotAnalysisCaptureBadge: $("shotAnalysisCaptureBadge"),
    shotAnalysisRetentionSummary: $("shotAnalysisRetentionSummary"),
    shotAnalysisEventSummary: $("shotAnalysisEventSummary"),
    shotAnalysisDownloadLogBtn: $("shotAnalysisDownloadLogBtn"),
    shotAnalysisDownloadVideoBtn: $("shotAnalysisDownloadVideoBtn"),
    shotAnalysisNewSessionBtn: $("shotAnalysisNewSessionBtn"),
    shotDatasetRepetitions: $("shotDatasetRepetitions"),
    shotDatasetInterval: $("shotDatasetInterval"),
    shotDatasetSummary: $("shotDatasetSummary"),
    shotDatasetStartBtn: $("shotDatasetStartBtn"),
    shotDatasetStatus: $("shotDatasetStatus"),
    shotDatasetBadge: $("shotDatasetBadge"),
    shotDatasetDownloadBtn: $("shotDatasetDownloadBtn"),
    shotAnalysisDataset: $("shotAnalysisDataset"),
    shotSinglePreset: $("shotSinglePreset"),
    shotTrackingExposure: $("shotTrackingExposure"),
    shotSingleCaptureBtn: $("shotSingleCaptureBtn"),
    shotSingleStatus: $("shotSingleStatus"),
    playerModelSelect: $("playerModelSelect"),
    playerModelName: $("playerModelName"),
    playerTimingSpeed: $("playerTimingSpeed"),
    playerTimingSpeedOutput: $("playerTimingSpeedOutput"),
    newPlayerModelBtn: $("newPlayerModelBtn"),
    duplicatePlayerModelBtn: $("duplicatePlayerModelBtn"),
    deletePlayerModelBtn: $("deletePlayerModelBtn"),
  };

  let startupNotice = "";
  let builtInCatalog = null;
  let library = null;
  let libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: null };
  let trainingProgress = loadTrainingProgress();
  let folderDialogMode = null;
  let selection = null;
  let connectionDrag = null;
  let canvasPan = null;
  let graphZoom = 1;
  let poseDrag = null;
  let suppressClickUntil = 0;
  let toastTimer = null;
  let confirmCallback = null;
  let confirmCancelCallback = null;
  let appView = "library";
  let appHistory = [];
  const acknowledgedTrajectoryWarnings = new Set();
  let inspectorOpen = false;
  let playbackToken = 0;
  let playbackRunning = false;
  let calibrationTestRunning = false;
  let calibrationTestMessage = "";
  let calibrationFeedRunning = false;
  let calibrationFeedToken = 0;
  let activeNodeRef = null;
  let activeEdgeRef = null;
  let runtimeCounterDisplay = new Map();
  let calibrationViewTransform = null;
  let robotLogLines = [];
  let stopPromise = null;
  let liveTuning = null;
  let shotEditorMode = "intuitive";
  const liveTuningCache = new Map();
  let liveTuningRevision = 0;
  let playbackLiveContext = null;
  let playbackUpdateLock = Promise.resolve();
  let liveRetuneTimer = null;
  let liveRetunePending = false;
  let liveRetuneInFlight = false;
  let runPreviewPage = 0;
  let runPreviewCache = null;
  let runPreviewTimer = null;
  let runPreviewPointerStart = null;
  let pendingRobotAction = null;
  let pendingRobotReason = "";
  let robotConnectAttempt = null;
  let robotIdleTimer = null;
  let robotLastUseAt = Date.now();
  let robotIdleDisconnecting = false;
  let robotIdleStopTimer = null;
  let robotLastShotAt = Date.now();
  let robotIdleStopping = false;
  let robotIdleStopIssued = false;
  let poseCalibrationState = null;
  let poseCalibrationDrag = null;
  let poseCalibrationView = "top";
  let tiltCapture = null;
  let poseMeasurementGesture = null;
  let poseStaleAcknowledged = false;
  const shotVariationCache = new Map();
  const shotEnvelopeCache = new Map();
  const variationFeasibleSamplesCache = new Map();
  const intuitiveComputeRevisions = new Map();
  const intuitiveFeedbackByNodeId = new Map();
  const manualFeedbackByNodeId = new Map();
  const trajectoryPlotBoundsByNodeId = new Map();
  const timingRangeCache = new Map();
  let shotVariationRng = ShotVariation?.createRng(Date.now());
  let developerSettings = loadDeveloperSettings();
  let shotAnalysisStream = null;
  let shotAnalysisRecorder = null;
  let shotAnalysisNativeCameraActive = false;
  let shotAnalysisNativeRecording = false;
  let shotAnalysisRecordingTransitionPromise = null;
  let shotAnalysisInterruptedRecordingPromise = null;
  let shotAnalysisNativeCameraId = "";
  let shotAnalysisNativeVideoSize = { width:1920, height:1080 };
  let shotAnalysisNativeFrameRate = 30;
  let shotAnalysisNativeAudioEnabled = false;
  let shotAnalysisNativeCameraInfo = null;
  let shotAnalysisNativeAppliedSettings = null;
  let nativeCameraRequestCounter = 0;
  let activeNativeCalibrationRequestId = "";
  const nativeCameraRequests = new Map();
  let nativeCameraViewportFrameId = null;
  let nativeCameraViewportSignature = "";
  let nativeCameraOverlayFrameId = null;
  let shotAnalysisRecorderChunks = [];
  let shotAnalysisVideoBlob = null;
  let shotAnalysisNativeVideoName = "";
  let shotAnalysisNativeVideoBytes = 0;
  let shotAnalysisNativeVideoMimeType = "video/mp4";
  let shotAnalysisSession = null;
  let shotAnalysisImages = [];
  let shotAnalysisWorkingLandmarks = [];
  let shotAnalysisMarking = false;
  let shotAnalysisCalibrationRunning = false;
  let shotAnalysisFrameCallbackId = null;
  let shotAnalysisRecoveryPromise = null;
  let shotAnalysisCameraStartPromise = null;
  let nativeMotionDrainTimer = null;
  let nativeMotionCaptureActive = false;
  let shotDatasetCaptureRunning = false;
  let shotDatasetCaptureStarting = false;
  let shotDatasetDelivered = 0;
  let shotAnalysisExpectedShot = null;
  let shotDatasetFinalizePromise = null;
  let resolveShotDatasetFinalize = null;
  let shotDatasetFinalizeAction = null;
  let shotDatasetRequestedFinishReason = "";
  let shotAnalysisVideoDevices = [];
  let shotDatasetTransient = null;
  let shotDatasetAutomationConfig = null;
  let shotSingleCaptureRunning = false;
  let shotAnalysisActiveCaptureId = "";

  const Protocol = globalThis.PongbotProtocol;
  const NOVA_LIMITS = Protocol?.FIRMWARE_LIMITS;
  const RobotController = globalThis.NovaBleController;
  const robot = Protocol && RobotController ? new RobotController() : null;

  globalThis.__nativeCameraEvent = payload => {
    let detail;
    try { detail = typeof payload === "string" ? JSON.parse(payload) : payload; }
    catch (error) { console.error("Malformed native camera event", error); return; }
    const pending = nativeCameraRequests.get(detail?.requestId);
    if (pending && (detail.type === "error" || pending.types.includes(detail.type))) {
      nativeCameraRequests.delete(detail.requestId);
      if (detail.type === "error") pending.reject(new Error(detail.message || "Native camera error"));
      else pending.resolve(detail);
    }
    if (["camera-disconnected", "camera-suspended", "standalone-audio-interrupted"].includes(detail?.type)) {
      const run = drillRecordingRun;
      if (run && (run.ownsCamera || run.standaloneAudio || detail.type === "standalone-audio-interrupted")) {
        if (detail.type !== "standalone-audio-interrupted") {
          for (const request of nativeCameraRequests.values()) request.reject(new Error("The camera was interrupted."));
          nativeCameraRequests.clear();
        }
        run.interruption = detail;
        run.endReason = detail.type;
        run.manifest.error ||= detail.recordingError || "Android interrupted capture.";
        if (run.manifest.captureOnly) void automationStopDrillRecording();
        else void stopPlayback();
        return;
      }
      if (drillPreview && detail.type !== "standalone-audio-interrupted") {
        for (const request of nativeCameraRequests.values()) request.reject(new Error("The camera was interrupted."));
        nativeCameraRequests.clear();
        $("drillCameraPreviewStatus").textContent = "Camera interrupted. Close and reopen the preview.";
        return;
      }
    }
    if (detail?.type === "camera-disconnected" || detail?.type === "camera-suspended") {
      const interruptionError = new Error(detail.type === "camera-suspended" ? "Camera was paused by Android." : "Camera disconnected.");
      nativeCameraRequests.forEach(request => request.reject(interruptionError));
      nativeCameraRequests.clear();
      const interruptedRecording = shotAnalysisNativeRecording || Boolean(detail.recordingInterrupted);
      shotAnalysisNativeCameraActive = false;
      shotAnalysisNativeRecording = false;
      shotAnalysisNativeAudioEnabled = false;
      shotAnalysisNativeAppliedSettings = null;
      if (interruptedRecording) stopNativeMotionCapture();
      setNativeCameraUiActive(false);
      if (detail.url) {
        const interrupted = acceptNativeRecording(detail, "recording-interrupted")
          .catch(error => { analysisLog("recording-error", { message:error.message, reason:detail.type }); })
          .finally(() => {
            if (shotAnalysisInterruptedRecordingPromise === interrupted) shotAnalysisInterruptedRecordingPromise = null;
          });
        shotAnalysisInterruptedRecordingPromise = interrupted;
      }
      if (els.shotAnalysisCameraStatus) els.shotAnalysisCameraStatus.textContent = detail.type === "camera-suspended" ? "Camera paused; resuming when the app becomes visible." : "Camera disconnected.";
      if (shotDatasetCaptureRunning) {
        void (async () => {
          shotDatasetRequestedFinishReason = "camera-interrupted";
          await stopPlayback();
          await shotDatasetFinalizeAction?.(shotDatasetRequestedFinishReason);
        })();
      }
      if (shotSingleCaptureRunning) {
        shotSingleCaptureRunning = false;
        if (els.shotSingleStatus) els.shotSingleStatus.textContent = "Single-ball capture was interrupted by Android; any finalized media remains available.";
      }
      renderShotAnalysisControls();
    }
  };

  function assertRequiredElements() {
    const missing = Object.entries(els)
      .filter(([, element]) => element == null)
      .map(([name]) => name);
    if (missing.length) {
      throw new Error(`Missing required page element(s): ${missing.join(", ")}`);
    }
  }

  function initializeLibrary() {
    const loaded = loadLibrary();
    if (loaded) return loaded;
    startupNotice = "Built-in training drills are ready. Your own drills are stored separately under My drills.";
    return makeUserLibrary();
  }

  function makeUserLibrary(calibration = defaultCalibration()) {
    const playerModel = AdaptiveTiming.normalizePlayerModel(AdaptiveTiming.DEFAULT_PLAYER_MODEL);
    return {
      schemaVersion: SCHEMA_VERSION,
      activeDrillSource: "builtin",
      activeDrillId: builtInCatalog?.defaultDrillId ?? null,
      calibration: sanitizeCalibration(calibration),
      robotSettings: defaultRobotSettings(),
      playerModels: [playerModel],
      activePlayerModelId: playerModel.id,
      folders: [],
      drills: [],
      skills: [],
    };
  }

  function repairLibraryIfNeeded() {
    if (!library || typeof library !== "object") library = makeUserLibrary();
    if (!Array.isArray(library.drills)) library.drills = [];
    if (!Array.isArray(library.folders)) library.folders = [];
    if (!Array.isArray(library.skills)) library.skills = [];
    library.schemaVersion = SCHEMA_VERSION;
    if (!library.calibration) library.calibration = defaultCalibration();
    library.robotSettings = sanitizeRobotSettings(library.robotSettings);
    library.playerModels = sanitizePlayerModels(library.playerModels);
    if (!library.playerModels.some(model => model.id === library.activePlayerModelId)) {
      library.activePlayerModelId = library.playerModels[0].id;
    }

    const folderIds = new Set(library.folders.map(folder => folder.id));
    library.folders = library.folders
      .filter(folder => folder && typeof folder.id === "string" && typeof folder.name === "string")
      .map(folder => ({
        id: folder.id,
        name: String(folder.name || "Folder").trim() || "Folder",
        parentId: folderIds.has(folder.parentId) && folder.parentId !== folder.id ? folder.parentId : null,
      }));
    const validFolderIds = new Set(library.folders.map(folder => folder.id));
    library.drills.forEach(drill => {
      if (!validFolderIds.has(drill.folderId)) drill.folderId = null;
    });

    const source = library.activeDrillSource === "user" ? "user" : "builtin";
    const activeExists = source === "user"
      ? library.drills.some(drill => drill.id === library.activeDrillId)
      : builtInCatalog?.drills.some(drill => drill.id === library.activeDrillId);
    if (!activeExists) {
      const firstUser = library.drills[0];
      if (builtInCatalog?.defaultDrillId) {
        library.activeDrillSource = "builtin";
        library.activeDrillId = builtInCatalog.defaultDrillId;
      } else if (firstUser) {
        library.activeDrillSource = "user";
        library.activeDrillId = firstUser.id;
      } else {
        library.activeDrillSource = "user";
        library.activeDrillId = null;
      }
    }
    return library;
  }

  function makeId(prefix) {
    if (globalThis.crypto?.randomUUID) return `${prefix}-${crypto.randomUUID()}`;
    return `${prefix}-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function regulationTable() {
    return { length: 2.74, width: 1.525, netHeight: 0.1525 };
  }

  function spinsightReferenceCurve() {
    return [
      { level: 0.0, maxSpinSetting: 2, maxSpinRps: 13.2, estimated: true },
      { level: 0.5, maxSpinSetting: 3, maxSpinRps: 19.8, estimated: true },
      { level: 1.0, maxSpinSetting: 4, maxSpinRps: 26.4, estimated: true },
      { level: 1.5, maxSpinSetting: 5, maxSpinRps: 28 },
      { level: 2.0, maxSpinSetting: 6, maxSpinRps: 36 },
      { level: 2.5, maxSpinSetting: 7, maxSpinRps: 43 },
      { level: 3.0, maxSpinSetting: 8, maxSpinRps: 52 },
      { level: 3.5, maxSpinSetting: 9, maxSpinRps: 56 },
      { level: 4.0, maxSpinSetting: 10, maxSpinRps: 61 },
      { level: 4.5, maxSpinSetting: 10, maxSpinRps: 66 },
      { level: 5.0, maxSpinSetting: 9, maxSpinRps: 59 },
      { level: 5.5, maxSpinSetting: 8, maxSpinRps: 53 },
      { level: 6.0, maxSpinSetting: 8, maxSpinRps: 53 },
      { level: 6.5, maxSpinSetting: 7, maxSpinRps: 46 },
      { level: 7.0, maxSpinSetting: 6, maxSpinRps: 42 },
      { level: 7.5, maxSpinSetting: 5, maxSpinRps: 33 },
      { level: 8.0, maxSpinSetting: 4, maxSpinRps: 28 },
      { level: 8.5, maxSpinSetting: 3, maxSpinRps: 21 },
      { level: 9.0, maxSpinSetting: 2, maxSpinRps: 16 },
      { level: 9.5, maxSpinSetting: 1, maxSpinRps: 13 },
      { level: 10.0, maxSpinSetting: 0, maxSpinRps: 0 },
    ];
  }
  function dragCoefficientModel() {
    return BallTrajectoryModel.dragCoefficientModel();
  }

  function magnusCoefficientModel() {
    return BallTrajectoryModel.magnusCoefficientModel();
  }

  function defaultPhysicsCalibration() {
    return {
      ballDiameterM: .04,
      ballMassKg: .0027,
      airTemperatureC: 20,
      airPressureKpa: 101.325,
      dryAirGasConstant: 287.05,
      sutherlandMu0: 1.716e-5,
      sutherlandT0: 273.15,
      sutherlandS: 110.4,
      dragScale: 1,
      magnusScale: 1,
      wind: { x: 0, y: 0, z: 0 },
    };
  }

  function defaultNovaCalibration() {
    const speedModel = LaunchModel.sanitizeLinearModel(LaunchModel.constants.DEFAULT_LINEAR_EXIT_MODEL);
    return {
      rawAtZeroSpeedLevel: 969.9321047526674,
      rawPerSpeedLevel: 630.455868089234,
      rawDeltaPerSpinLevel: 342.036255843120,
      upDownAtZeroDeg: 10,
      upDownPerDegree: 3,
      yawDegreesPerPlacement: 2.2,
      spinsightCurve: spinsightReferenceCurve(),
      speedModel,
    };
  }
  function defaultGuidedCalibration() {
    const plan = GuidedCalibration.buildPlan({
      placement: "ground",
      baseBackXFromNearEdgeM: 0,
      speedModel: defaultNovaCalibration().speedModel,
      elevationMinDeg: 5,
      elevationMaxDeg: 45,
      elevationCount: 5,
      speedMinRaw: 2000,
      speedMaxRaw: 3000,
      speedCount: 6,
    });
    return {
      placement: "ground",
      distanceReference: "base_back",
      baseBackXcm: 0,
      measurementOffsetCm: 0,
      tableHeightCm: 76,
      repeatCount: 3,
      elevationMinDeg: 5,
      elevationMaxDeg: 45,
      elevationCount: 5,
      speedMinRaw: 2000,
      speedMaxRaw: 3000,
      speedCount: 6,
      currentIndex: 0,
      shots: plan.shots || [],
      planSignature: "",
      lastResult: null,
    };
  }
  function defaultCalibration() {
    return {
      geometryReference: ROBOT_GEOMETRY_REFERENCE,
      pose: { x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table" },
      poseSession: PoseCalibration?.sanitizeSession({}, { x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table" }) || null,
      placementMode: "table",
      tableHeight: 0.76,
      table: regulationTable(),
      rotationType: 0,
      gravity: 9.80665,
      timeStep: 0.004,
      maxFlightTime: 4.0,
      physics: defaultPhysicsCalibration(),
      nova: defaultNovaCalibration(),
      testShot: { speedMps: 8.0, spinRps: 22, elevationDeg: 4, aimDeg: 0 },
      guided: defaultGuidedCalibration(),
    };
  }

  function defaultRobotSettings() {
    return { stopAfterNoShotMinutes: 2, disconnectAfterIdleMinutes: 10 };
  }

  function sanitizeRobotSettings(raw = {}) {
    const stopAllowed = new Set([0, 1, 2, 5, 10]);
    const disconnectAllowed = new Set([0, 5, 10, 15, 30, 60]);
    const stopMinutes = Math.round(finite(raw.stopAfterNoShotMinutes, 2));
    const disconnectMinutes = Math.round(finite(raw.disconnectAfterIdleMinutes, 10));
    return {
      stopAfterNoShotMinutes: stopAllowed.has(stopMinutes) ? stopMinutes : 2,
      disconnectAfterIdleMinutes: disconnectAllowed.has(disconnectMinutes) ? disconnectMinutes : 10,
    };
  }

  function defaultDrill(name = "Custom drill") {
    return {
      id: makeId("drill"),
      name,
      description: "",
      tags: [],
      // Expected physical placement for this drill. x/y refer to the back of the base.
      robotPoseReference: "base_back",
      robotPose: { x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table" },
      startNodeId: null,
      settings: { repetitions: 3, delayBetweenSets: 0 },
      nodes: [],
      edges: [],
    };
  }

  function adaptiveTimingSpec(speedPct = 100) {
    return { mode: "adaptive", speedPct: clamp(speedPct, 50, 200, 100) };
  }

  function manualTimingSpec(delaySeconds = 0) {
    return { mode: "manual", delaySeconds: clamp(delaySeconds, 0, 3600, 0) };
  }

  function activePlayerModel() {
    const models = library?.playerModels || [];
    return models.find(model => model.id === library.activePlayerModelId)
      || models[0]
      || AdaptiveTiming.normalizePlayerModel(AdaptiveTiming.DEFAULT_PLAYER_MODEL);
  }

  function sanitizePlayerModels(rawModels) {
    const source = Array.isArray(rawModels) && rawModels.length ? rawModels : [AdaptiveTiming.DEFAULT_PLAYER_MODEL];
    const used = new Set();
    return source.slice(0, 24).map((raw, index) => {
      let id = String(raw?.id || `player-${index + 1}`);
      while (used.has(id)) id = `${id}-${index + 1}`;
      used.add(id);
      return AdaptiveTiming.normalizePlayerModel(raw, id);
    });
  }

  function uniqueDrillName(base, excludeId = null) {
    const clean = String(base || "Custom drill").trim() || "Custom drill";
    const used = new Set(library.drills.filter(d => d.id !== excludeId).map(d => d.name.toLowerCase()));
    if (!used.has(clean.toLowerCase())) return clean;
    let i = 2;
    while (used.has(`${clean} ${i}`.toLowerCase())) i += 1;
    return `${clean} ${i}`;
  }

  function isBallNodeType(type) {
    return type === "shot" || type === "serve";
  }

  function isBallNode(node) {
    return isBallNodeType(node?.type);
  }

  function uniqueShotName(drill, base = "Shot", excludeId = null) {
    const clean = String(base || "Shot").trim() || "Shot";
    const used = new Set(
      drill.nodes
        .filter(node => isBallNode(node) && node.id !== excludeId)
        .map(node => node.label.toLowerCase())
    );
    if (!used.has(clean.toLowerCase())) return clean;
    const stem = clean.replace(/\s+\d+$/, "");
    let i = 2;
    while (used.has(`${stem} ${i}`.toLowerCase())) i += 1;
    return `${stem} ${i}`;
  }

  function makeShot(drill, label = "Shot") {
    return {
      id: makeId("shot"),
      type: "shot",
      label: uniqueShotName(drill, label),
      x: 300,
      y: 260,
      params: { speedMps: 6.26, spinRps: 10, elevationDeg: 10.3, aimDeg: 0 },
    };
  }

  function makeServe(drill, label = "Serve") {
    return {
      id: makeId("serve"),
      type: "serve",
      label: uniqueShotName(drill, label),
      x: 300,
      y: 260,
      params: { speedMps: 5.0, spinRps: -8, elevationDeg: -16.0, aimDeg: 0 },
    };
  }

  function defaultIntuitiveVariation(node) {
    let params = node.params;
    // Initialize outcome intervals from the same Nova-representable trajectory
    // the interval sampler validates. Using the ideal unquantized flight here
    // could make the untouched default shot exclude itself.
    let prediction = novaFeasiblePrediction(params, null, trajectoryOptionsForNode(node));
    if (!receiverPredictionValid(node, prediction)) {
      const nearest = shotEnvelopeCloud(node).reduce((best, point) => {
        const score = ((point.params.speedMps - params.speedMps) / 5) ** 2
          + ((point.params.spinRps - params.spinRps) / 40) ** 2
          + ((point.params.elevationDeg - params.elevationDeg) / 20) ** 2
          + ((point.params.aimDeg - params.aimDeg) / 30) ** 2;
        return !best || score < best.score ? { point, score } : best;
      }, null)?.point;
      if (nearest) {
        params = nearest.params;
        prediction = nearest.prediction || predictTrajectory(params, null, trajectoryOptionsForNode(node));
      }
    }
    const landing = receiverLanding(prediction, node.type === "serve");
    const depthCm = landing ? (landing.x - prediction.table.length / 2) * 100 : prediction.table.length * 25;
    const lateralCm = landing ? landing.y * 100 : 0;
    const clearanceCm = Number.isFinite(prediction.net?.clearanceM) ? prediction.net.clearanceM * 100 : 8;
    const tableDepthCm = prediction.table.length * 50;
    const tableHalfWidthCm = prediction.table.width * 50;
    const spread = node.type === "serve"
      ? { depthCm: 6, lateralCm: 8, clearanceCm: 1.5, speedMps: .3, spinRps: 4 }
      : { depthCm: 15, lateralCm: 18, clearanceCm: 3, speedMps: .8, spinRps: 10 };
    return ShotVariation.normalizeVariation({
      enabled: true,
      placement: {
        depthMinCm: Math.max(0, depthCm - spread.depthCm),
        depthMaxCm: Math.min(tableDepthCm, depthCm + spread.depthCm),
        lateralMinCm: Math.max(-tableHalfWidthCm, lateralCm - spread.lateralCm),
        lateralMaxCm: Math.min(tableHalfWidthCm, lateralCm + spread.lateralCm),
      },
      speed: { minMps: params.speedMps - spread.speedMps, maxMps: params.speedMps + spread.speedMps },
      spin: { minRps: params.spinRps - spread.spinRps, maxRps: params.spinRps + spread.spinRps },
      clearance: { minCm: clearanceCm - spread.clearanceCm, maxCm: clearanceCm + spread.clearanceCm },
    }, params, prediction.net?.clearanceM);
  }

  function makeRandom(label = "Weighted random") {
    return { id: makeId("random"), type: "random", label, x: 300, y: 260 };
  }

  function makeDrillNode(label = "Sub-drill", referencedDrillId = null) {
    return { id: makeId("subdrill"), type: "drill", label, x: 300, y: 260, referencedDrillId };
  }

  function makeCounter(label = "Repeater") {
    return { id: makeId("counter"), type: "counter", label, x: 300, y: 260, startCount: 2, clearOnNodeIds: [] };
  }

  const DEFAULT_LIBRARY_VERSION = 10;

  const DEFAULT_VARIATION_PROFILES = Object.freeze({
    neutral: Object.freeze({ depthCm: 10, lateralCm: 12, clearanceDeltaCm: 2, speedDeltaMps: .5, spinDeltaRps: 2 }),
    shortNeutral: Object.freeze({ depthCm: 8, lateralCm: 8, clearanceDeltaCm: 1.5, speedDeltaMps: .4, spinDeltaRps: 2 }),
    short: Object.freeze({ depthCm: 8, lateralCm: 8, clearanceDeltaCm: 1.5, speedDeltaMps: .4, spinDeltaRps: 4 }),
    rally: Object.freeze({ depthCm: 12, lateralCm: 10, clearanceDeltaCm: 2, speedDeltaMps: .65, spinDeltaRps: 6 }),
    deep: Object.freeze({ depthCm: 7, lateralCm: 7, clearanceDeltaCm: 1.5, speedDeltaMps: .5, spinDeltaRps: 5 }),
    spin: Object.freeze({ depthCm: 10, lateralCm: 10, clearanceDeltaCm: 2, speedDeltaMps: .55, spinDeltaRps: 8 }),
    fast: Object.freeze({ depthCm: 6, lateralCm: 7, clearanceDeltaCm: 1.5, speedDeltaMps: .45, spinDeltaRps: 4 }),
    serveShort: Object.freeze({ depthCm: 4, lateralCm: 4, clearanceDeltaCm: .8, speedDeltaMps: .18, spinDeltaRps: 2 }),
    serveFast: Object.freeze({ depthCm: 5, lateralCm: 5, clearanceDeltaCm: 1, speedDeltaMps: .25, spinDeltaRps: 3 }),
  });

  // Re-solved for the fixed pivot-chain release geometry with the back of the base
  // centered on the near edge. Targets preserve the previous modeled placements.
  const DEFAULT_SHOT_PRESETS = Object.freeze({
    noSpinCenter: {
      label: "No-spin center",
      variationProfile: "neutral",
      params: { speedMps: 5.84, spinRps: 0, elevationDeg: 10.3, aimDeg: 0 },
      target: { xM: 2.154, yM: 0, netClearanceCm: 10.1 },
    },
    shortNoSpin: {
      label: "Short no-spin",
      variationProfile: "shortNeutral",
      params: { speedMps: 4.84, spinRps: 0, elevationDeg: 14.3, aimDeg: 0 },
      target: { xM: 1.950, yM: 0, netClearanceCm: 10.0 },
    },
    shortBackspinForehand: {
      label: "Short underspin to forehand",
      variationProfile: "short",
      params: { speedMps: 4.85, spinRps: -18, elevationDeg: 11.4, aimDeg: 13.8 },
      target: { xM: 1.951, yM: 0.420, netClearanceCm: 8.0 },
    },
    shortBackspinBackhand: {
      label: "Short underspin to backhand",
      variationProfile: "short",
      params: { speedMps: 4.85, spinRps: -18, elevationDeg: 11.4, aimDeg: -13.8 },
      target: { xM: 1.951, yM: -0.420, netClearanceCm: 8.0 },
    },
    topspinForehand: {
      label: "Topspin to forehand",
      variationProfile: "rally",
      params: { speedMps: 7.51, spinRps: 22, elevationDeg: 8.9, aimDeg: 13.5 },
      target: { xM: 2.253, yM: 0.481, netClearanceCm: 10.1 },
    },
    topspinBackhand: {
      label: "Topspin to backhand",
      variationProfile: "rally",
      params: { speedMps: 7.51, spinRps: 22, elevationDeg: 8.9, aimDeg: -13.5 },
      target: { xM: 2.253, yM: -0.481, netClearanceCm: 10.1 },
    },
    deepTopspinForehand: {
      label: "Long wide topspin to forehand",
      variationProfile: "deep",
      params: { speedMps: 8.96, spinRps: 22, elevationDeg: 7.1, aimDeg: 12.8 },
      target: { xM: 2.449, yM: 0.500, netClearanceCm: 10.0 },
    },
    deepTopspinBackhand: {
      label: "Long wide topspin to backhand",
      variationProfile: "deep",
      params: { speedMps: 8.96, spinRps: 22, elevationDeg: 7.1, aimDeg: -12.8 },
      target: { xM: 2.449, yM: -0.500, netClearanceCm: 10.0 },
    },
    topspinElbow: {
      label: "Topspin to elbow",
      variationProfile: "rally",
      params: { speedMps: 7.25, spinRps: 22, elevationDeg: 9.1, aimDeg: 0 },
      target: { xM: 2.252, yM: 0, netClearanceCm: 10.0 },
    },
    heavyTopspin: {
      label: "Heavy topspin center",
      variationProfile: "spin",
      params: { speedMps: 6.90, spinRps: 35, elevationDeg: 11.1, aimDeg: 0 },
      target: { xM: 2.249, yM: 0, netClearanceCm: 12.0 },
    },
    backspinForehand: {
      label: "Backspin to forehand",
      variationProfile: "spin",
      params: { speedMps: 4.96, spinRps: -18, elevationDeg: 13.1, aimDeg: 12.8 },
      target: { xM: 2.082, yM: 0.419, netClearanceCm: 12.1 },
    },
    backspinBackhand: {
      label: "Backspin to backhand",
      variationProfile: "spin",
      params: { speedMps: 4.96, spinRps: -18, elevationDeg: 13.1, aimDeg: -12.8 },
      target: { xM: 2.082, yM: -0.419, netClearanceCm: 12.1 },
    },
    backspinCenter: {
      label: "Backspin center",
      variationProfile: "spin",
      params: { speedMps: 4.84, spinRps: -18, elevationDeg: 13.4, aimDeg: 0 },
      target: { xM: 2.081, yM: 0, netClearanceCm: 12.0 },
    },
    deepBackspinForehand: {
      label: "Deep push feed to forehand",
      variationProfile: "spin",
      params: { speedMps: 5.9, spinRps: -22, elevationDeg: 8, aimDeg: 11.5 },
      target: { xM: 2.277, yM: 0.414, netClearanceCm: 9.8 },
    },
    deepBackspinBackhand: {
      label: "Deep push feed to backhand",
      variationProfile: "spin",
      params: { speedMps: 5.9, spinRps: -22, elevationDeg: 8, aimDeg: -11.5 },
      target: { xM: 2.277, yM: -0.414, netClearanceCm: 9.8 },
    },
    deepBackspinCenter: {
      label: "Deep push feed to middle",
      variationProfile: "spin",
      params: { speedMps: 5.9, spinRps: -22, elevationDeg: 8, aimDeg: 0 },
      target: { xM: 2.318, yM: 0, netClearanceCm: 10.1 },
    },
    fastDeepForehand: {
      label: "Fast deep to forehand",
      variationProfile: "fast",
      params: { speedMps: 8.58, spinRps: 15, elevationDeg: 7.1, aimDeg: 12.3 },
      target: { xM: 2.450, yM: 0.480, netClearanceCm: 10.0 },
    },
    fastDeepBackhand: {
      label: "Fast deep to backhand",
      variationProfile: "fast",
      params: { speedMps: 8.58, spinRps: 15, elevationDeg: 7.1, aimDeg: -12.3 },
      target: { xM: 2.450, yM: -0.480, netClearanceCm: 10.0 },
    },
    fastDeepCenter: {
      label: "Fast deep center",
      variationProfile: "fast",
      params: { speedMps: 8.31, spinRps: 15, elevationDeg: 7.2, aimDeg: 0 },
      target: { xM: 2.450, yM: 0, netClearanceCm: 10.0 },
    },
    middleForehandTopspin: {
      label: "Topspin to forehand-middle",
      variationProfile: "rally",
      params: { speedMps: 7.28, spinRps: 22, elevationDeg: 9.1, aimDeg: 5.7 },
      target: { xM: 2.249, yM: 0.200, netClearanceCm: 10.0 },
    },
    middleBackhandTopspin: {
      label: "Topspin to backhand-middle",
      variationProfile: "rally",
      params: { speedMps: 7.28, spinRps: 22, elevationDeg: 9.1, aimDeg: -5.7 },
      target: { xM: 2.249, yM: -0.200, netClearanceCm: 10.0 },
    },
  });

  // These serve presets are modeled from release through both table contacts.
  // The names describe only spin axes the current robot/flight model can express.
  const DEFAULT_SERVE_PRESETS = Object.freeze({
    shortBackspinBackhand: {
      label: "Short backspin to backhand",
      variationProfile: "serveShort",
      params: { speedMps: 4.6, spinRps: -18, elevationDeg: -16, aimDeg: -8 },
      target: { firstXM: .89, firstYM: -.09, secondXM: 2.05, secondYM: -.25, thirdXM: 2.62, thirdYM: -.34, netClearanceCm: 4.1 },
    },
    shortBackspinForehand: {
      label: "Short backspin to forehand",
      variationProfile: "serveShort",
      params: { speedMps: 4.6, spinRps: -18, elevationDeg: -16, aimDeg: 8 },
      target: { firstXM: .89, firstYM: .09, secondXM: 2.05, secondYM: .25, thirdXM: 2.62, thirdYM: .34, netClearanceCm: 4.1 },
    },
    shortNoSpinMiddle: {
      label: "Short no-spin to middle",
      variationProfile: "serveShort",
      params: { speedMps: 4.6, spinRps: 0, elevationDeg: -16, aimDeg: 0 },
      target: { firstXM: .87, firstYM: 0, secondXM: 1.97, secondYM: 0, thirdXM: 2.69, thirdYM: 0, netClearanceCm: 4.7 },
    },
    fastLongTopspinBackhand: {
      label: "Fast long topspin to backhand",
      variationProfile: "serveFast",
      params: { speedMps: 6.2, spinRps: 12, elevationDeg: -18, aimDeg: -8 },
      target: { firstXM: .86, firstYM: -.09, secondXM: 2.45, secondYM: -.31, thirdClipped: true, netClearanceCm: 7.5 },
    },
    fastLongTopspinForehand: {
      label: "Fast long topspin to forehand",
      variationProfile: "serveFast",
      params: { speedMps: 6.2, spinRps: 12, elevationDeg: -18, aimDeg: 8 },
      target: { firstXM: .86, firstYM: .09, secondXM: 2.45, secondYM: .31, thirdClipped: true, netClearanceCm: 7.5 },
    },
  });

  const DATASET_PROTOCOL_VERSION = 1;
  const DATASET_PROTOCOL_TAG = "developer-dataset-v1";
  const DATASET_SHOT_CONDITIONS = Object.freeze([
    Object.freeze({ id:"short-no-spin", presetKey:"shortNoSpin" }),
    Object.freeze({ id:"medium-no-spin", presetKey:"noSpinCenter" }),
    Object.freeze({ id:"short-underspin-left", presetKey:"shortBackspinForehand" }),
    Object.freeze({ id:"short-underspin-right", presetKey:"shortBackspinBackhand" }),
    Object.freeze({ id:"deep-underspin-center", presetKey:"deepBackspinCenter" }),
    Object.freeze({ id:"topspin-left", presetKey:"topspinForehand" }),
    Object.freeze({ id:"topspin-right", presetKey:"topspinBackhand" }),
    Object.freeze({ id:"heavy-topspin-center", presetKey:"heavyTopspin" }),
    Object.freeze({ id:"fast-deep-left", presetKey:"fastDeepForehand" }),
    Object.freeze({ id:"fast-deep-right", presetKey:"fastDeepBackhand" }),
  ]);

  function variationForPreset(preset) {
    const profile = DEFAULT_VARIATION_PROFILES[preset.variationProfile];
    if (!profile) return null;
    const rounded = value => Number(value.toFixed(2));
    return {
      enabled: true,
      placement: { depthCm: profile.depthCm, lateralCm: profile.lateralCm },
      clearance: {
        minCm: rounded(Math.max(.2, preset.target.netClearanceCm - profile.clearanceDeltaCm)),
        maxCm: rounded(preset.target.netClearanceCm + profile.clearanceDeltaCm),
      },
      speed: {
        minMps: rounded(preset.params.speedMps - profile.speedDeltaMps),
        maxMps: rounded(preset.params.speedMps + profile.speedDeltaMps),
      },
      spin: {
        minRps: rounded(preset.params.spinRps - profile.spinDeltaRps),
        maxRps: rounded(preset.params.spinRps + profile.spinDeltaRps),
      },
    };
  }

  function presetShot(drill, key, label = null) {
    const preset = DEFAULT_SHOT_PRESETS[key];
    if (!preset) throw new Error(`Unknown built-in shot preset ${key}`);
    const shot = makeShot(drill, label || preset.label);
    shot.params = { ...preset.params };
    return shot;
  }

  function variedPresetShot(drill, key, label = null) {
    const shot = presetShot(drill, key, label);
    shot.variation = variationForPreset(DEFAULT_SHOT_PRESETS[key]);
    return shot;
  }

  function presetServe(drill, key, label = null, varied = false) {
    const preset = DEFAULT_SERVE_PRESETS[key];
    if (!preset) throw new Error(`Unknown built-in serve preset ${key}`);
    const serve = makeServe(drill, label || preset.label);
    serve.params = { ...preset.params };
    if (varied) serve.variation = variationForPreset(preset);
    return serve;
  }

  function buildDatasetProtocolDrill(repetitions, intervalSeconds, requestedConditions = DATASET_SHOT_CONDITIONS) {
    const count = Math.round(clamp(repetitions, 1, 20, 10));
    const interval = Math.round(clamp(intervalSeconds, .7, 2, 1.25) * 100) / 100;
    const conditions = Array.isArray(requestedConditions) && requestedConditions.length
      ? requestedConditions.map((item, index) => ({
        id:String(item.id || `condition-${index + 1}`),
        presetKey:String(item.presetKey || ""),
      })).filter(item => DEFAULT_SHOT_PRESETS[item.presetKey])
      : DATASET_SHOT_CONDITIONS;
    if (!conditions.length) throw new Error("Dataset automation did not specify any valid shot conditions.");
    const schedule = DeveloperShotAnalysis.balancedDatasetSchedule(conditions.map(item => item.id), count);
    const conditionMap = new Map(conditions.map(item => [item.id, item]));
    const drill = defaultDrill("Developer dataset · balanced trajectories");
    drill.description = `${schedule.length}-ball deterministic capture protocol · ${conditions.length} conditions × ${count} repetitions · ${interval.toFixed(2)} s interval.`;
    drill.tags = [DATASET_PROTOCOL_TAG, "dataset", "shot-analysis"];
    drill.settings = { repetitions:1, delayBetweenSets:interval };
    const manifestSchedule = schedule.map((sample, index) => {
      const condition = conditionMap.get(sample.conditionId);
      const preset = DEFAULT_SHOT_PRESETS[condition.presetKey];
      const node = presetShot(drill, condition.presetKey, `${String(sample.sampleIndex).padStart(3,"0")} · ${preset.label}`);
      node.x = 150 + (index % 4) * 320;
      node.y = 220 + Math.floor(index / 4) * 230;
      drill.nodes.push(node);
      if (index) drill.edges.push({
        id:makeId("edge"), source:drill.nodes[index - 1].id, sourceSlot:"next", target:node.id,
        weight:1, delaySeconds:interval,
      });
      return {
        ...sample,
        nodeId:node.id,
        label:preset.label,
        presetKey:condition.presetKey,
        authoredParams:{ ...preset.params },
        modeledTarget:{ ...preset.target },
      };
    });
    drill.startNodeId = drill.nodes[0]?.id || null;
    cleanupTransientDatasetDrill();
    shotDatasetTransient = {
      drillId:drill.id,
      previousSource:library.activeDrillSource,
      previousId:library.activeDrillId,
    };
    library.drills.push(drill);
    library.activeDrillSource = "user";
    library.activeDrillId = drill.id;
    return {
      drill,
      manifest:{
        protocol:"table-tennis-robot-studio/balanced-trajectory-dataset",
        version:DATASET_PROTOCOL_VERSION,
        conditionCount:conditions.length,
        repetitionsPerCondition:count,
        sampleCount:manifestSchedule.length,
        intervalSeconds:interval,
        order:"cyclic balanced rotation",
        schedule:manifestSchedule,
      },
    };
  }

  function cleanupTransientDatasetDrill() {
    if (!shotDatasetTransient) return;
    library.drills = library.drills.filter(drill => drill.id !== shotDatasetTransient.drillId);
    library.activeDrillSource = shotDatasetTransient.previousSource;
    library.activeDrillId = shotDatasetTransient.previousId;
    shotDatasetTransient = null;
  }

  function layoutSequence(nodes) {
    nodes.forEach((node, index) => {
      const column = index % 4;
      const row = Math.floor(index / 4);
      node.x = 150 + column * 320;
      node.y = 220 + row * 230;
    });
  }

  function sequenceDrill(name, steps, {
    repetitions = 12,
    intervalSeconds = .78,
    labels = [],
    varied = false,
  } = {}) {
    const drill = defaultDrill(name);
    drill.settings = { repetitions, delayBetweenSets: intervalSeconds };
    const shotFactory = varied ? variedPresetShot : presetShot;
    const nodes = steps.map((key, index) => shotFactory(drill, key, labels[index] || null));
    layoutSequence(nodes);
    drill.nodes.push(...nodes);
    drill.startNodeId = nodes[0]?.id ?? null;
    nodes.slice(0, -1).forEach((node, index) => {
      drill.edges.push({
        id: makeId("edge"), source: node.id, sourceSlot: "next", target: nodes[index + 1].id,
        weight: 1, delaySeconds: intervalSeconds,
      });
    });
    return drill;
  }

  function singleShotDrill(name, presetKey, { repetitions = 30, intervalSeconds = .8 } = {}) {
    return sequenceDrill(name, [presetKey], { repetitions, intervalSeconds });
  }

  function randomDrill(name, choices, {
    repetitions = 30,
    intervalSeconds = .8,
    randomLabel = "Random placement",
  } = {}) {
    const drill = defaultDrill(name);
    drill.settings = { repetitions, delayBetweenSets: intervalSeconds };
    const random = makeRandom(randomLabel);
    random.x = 170; random.y = 330;
    drill.nodes.push(random);
    drill.startNodeId = random.id;
    choices.forEach((choice, index) => {
      const shot = variedPresetShot(drill, choice.key, choice.label || null);
      shot.x = 560;
      shot.y = 130 + index * 210;
      drill.nodes.push(shot);
      drill.edges.push({
        id: makeId("edge"), source: random.id, sourceSlot: "branch", target: shot.id,
        weight: choice.weight ?? 1, delaySeconds: 0,
      });
    });
    return drill;
  }

  function backhandRandomForehandDrill() {
    const drill = defaultDrill("Drill: Backhand + random forehand");
    drill.settings = { repetitions: 16, delayBetweenSets: .8 };
    const bh = presetShot(drill, "topspinBackhand", "Backhand corner");
    bh.x = 150; bh.y = 330;
    const random = makeRandom("Middle or wide forehand");
    random.x = 475; random.y = 330;
    const middle = variedPresetShot(drill, "middleForehandTopspin", "Forehand from middle");
    middle.x = 820; middle.y = 180;
    const wide = variedPresetShot(drill, "topspinForehand", "Wide forehand");
    wide.x = 820; wide.y = 480;
    drill.nodes.push(bh, random, middle, wide);
    drill.startNodeId = bh.id;
    drill.edges.push(
      { id: makeId("edge"), source: bh.id, sourceSlot: "next", target: random.id, weight: 1, delaySeconds: .8 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: middle.id, weight: 1, delaySeconds: 0 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: wide.id, weight: 1, delaySeconds: 0 },
    );
    return drill;
  }

  function forehandBackhandRandomDrill() {
    const drill = defaultDrill("Drill: Forehand, backhand, random");
    drill.settings = { repetitions: 12, delayBetweenSets: .78 };
    const fh = presetShot(drill, "topspinForehand", "Forehand");
    const bh = presetShot(drill, "topspinBackhand", "Backhand");
    const random = makeRandom("Third ball anywhere");
    fh.x = 140; fh.y = 330;
    bh.x = 445; bh.y = 330;
    random.x = 750; random.y = 330;
    const options = [
      variedPresetShot(drill, "topspinBackhand", "Random · backhand"),
      variedPresetShot(drill, "topspinElbow", "Random · elbow"),
      variedPresetShot(drill, "topspinForehand", "Random · forehand"),
    ];
    options.forEach((shot, index) => { shot.x = 1080; shot.y = 100 + index * 230; });
    drill.nodes.push(fh, bh, random, ...options);
    drill.startNodeId = fh.id;
    drill.edges.push(
      { id: makeId("edge"), source: fh.id, sourceSlot: "next", target: bh.id, weight: 1, delaySeconds: .78 },
      { id: makeId("edge"), source: bh.id, sourceSlot: "next", target: random.id, weight: 1, delaySeconds: .78 },
      ...options.map(shot => ({ id: makeId("edge"), source: random.id, sourceSlot: "branch", target: shot.id, weight: 1, delaySeconds: 0 })),
    );
    return drill;
  }

  function openingToRandomRecoveryDrill(name, openingPresetKey, choices, {
    intervalSeconds = .88,
    repetitions = 14,
    randomLabel = "Recover to the next ball",
  } = {}) {
    const drill = defaultDrill(name);
    drill.settings = { repetitions, delayBetweenSets: intervalSeconds };
    const opening = variedPresetShot(drill, openingPresetKey, "Short underspin");
    opening.x = 150; opening.y = 330;
    const random = makeRandom(randomLabel);
    random.x = 500; random.y = 330;
    drill.nodes.push(opening, random);
    drill.startNodeId = opening.id;
    drill.edges.push({ id: makeId("edge"), source: opening.id, sourceSlot: "next", target: random.id, weight: 1, delaySeconds: intervalSeconds });
    choices.forEach((choice, index) => {
      const shot = variedPresetShot(drill, choice.key, choice.label || null);
      shot.x = 860; shot.y = 120 + index * 250;
      drill.nodes.push(shot);
      drill.edges.push({
        id: makeId("edge"), source: random.id, sourceSlot: "branch", target: shot.id,
        weight: choice.weight ?? 1, delaySeconds: 0,
      });
    });
    return drill;
  }

  function shortReceiveRandomAttackDrill() {
    const drill = defaultDrill("Match: Short receive → random long attack");
    drill.settings = { repetitions: 14, delayBetweenSets: .88 };
    const side = makeRandom("Short receive side");
    side.x = 120; side.y = 330;
    const shortBh = variedPresetShot(drill, "shortBackspinBackhand", "Short underspin · backhand");
    const shortFh = variedPresetShot(drill, "shortBackspinForehand", "Short underspin · forehand");
    shortBh.x = 430; shortBh.y = 190;
    shortFh.x = 430; shortFh.y = 470;
    const longRandom = makeRandom("Next attack");
    longRandom.x = 760; longRandom.y = 330;
    const longBh = variedPresetShot(drill, "deepTopspinBackhand", "Long topspin · backhand");
    const longElbow = variedPresetShot(drill, "topspinElbow", "Long topspin · elbow");
    const longFh = variedPresetShot(drill, "deepTopspinForehand", "Long topspin · forehand");
    [longBh, longElbow, longFh].forEach((shot, index) => { shot.x = 1100; shot.y = 90 + index * 240; });
    drill.nodes.push(side, shortBh, shortFh, longRandom, longBh, longElbow, longFh);
    drill.startNodeId = side.id;
    drill.edges.push(
      { id: makeId("edge"), source: side.id, sourceSlot: "branch", target: shortBh.id, weight: 1, delaySeconds: 0 },
      { id: makeId("edge"), source: side.id, sourceSlot: "branch", target: shortFh.id, weight: 1, delaySeconds: 0 },
      { id: makeId("edge"), source: shortBh.id, sourceSlot: "next", target: longRandom.id, weight: 1, delaySeconds: .88 },
      { id: makeId("edge"), source: shortFh.id, sourceSlot: "next", target: longRandom.id, weight: 1, delaySeconds: .88 },
      { id: makeId("edge"), source: longRandom.id, sourceSlot: "branch", target: longBh.id, weight: 3, delaySeconds: 0 },
      { id: makeId("edge"), source: longRandom.id, sourceSlot: "branch", target: longElbow.id, weight: 2, delaySeconds: 0 },
      { id: makeId("edge"), source: longRandom.id, sourceSlot: "branch", target: longFh.id, weight: 3, delaySeconds: 0 },
    );
    return drill;
  }

  function backhandExchangeSwitchDrill() {
    const drill = defaultDrill("Match: Backhand exchange → switch");
    drill.settings = { repetitions: 14, delayBetweenSets: .74 };
    const bh1 = presetShot(drill, "topspinBackhand", "Backhand exchange 1");
    const bh2 = presetShot(drill, "topspinBackhand", "Backhand exchange 2");
    const random = makeRandom("Stay or switch");
    bh1.x = 120; bh1.y = 330; bh2.x = 430; bh2.y = 330; random.x = 740; random.y = 330;
    const stay = variedPresetShot(drill, "topspinBackhand", "Stay backhand");
    const elbow = variedPresetShot(drill, "topspinElbow", "Switch to elbow");
    const wideFh = variedPresetShot(drill, "deepTopspinForehand", "Switch wide forehand");
    [stay, elbow, wideFh].forEach((shot, index) => { shot.x = 1080; shot.y = 90 + index * 240; });
    drill.nodes.push(bh1, bh2, random, stay, elbow, wideFh);
    drill.startNodeId = bh1.id;
    drill.edges.push(
      { id: makeId("edge"), source: bh1.id, sourceSlot: "next", target: bh2.id, weight: 1, delaySeconds: .74 },
      { id: makeId("edge"), source: bh2.id, sourceSlot: "next", target: random.id, weight: 1, delaySeconds: .74 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: stay.id, weight: 4, delaySeconds: 0 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: elbow.id, weight: 2, delaySeconds: 0 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: wideFh.id, weight: 3, delaySeconds: 0 },
    );
    return drill;
  }

  function weightedMatchRallyDrill() {
    const drill = defaultDrill("Match: Weighted rally");
    drill.settings = { repetitions: 8, delayBetweenSets: .78 };
    const repeater = makeCounter("Seven-ball rally");
    repeater.startCount = 7;
    repeater.x = 120; repeater.y = 330;
    const random = makeRandom("Match placement");
    random.x = 430; random.y = 330;
    const bh = variedPresetShot(drill, "topspinBackhand", "Backhand pressure");
    const elbow = variedPresetShot(drill, "topspinElbow", "Elbow pressure");
    const fh = variedPresetShot(drill, "topspinForehand", "Forehand pressure");
    [bh, elbow, fh].forEach((shot, index) => { shot.x = 780; shot.y = 90 + index * 240; });
    drill.nodes.push(repeater, random, bh, elbow, fh);
    drill.startNodeId = repeater.id;
    drill.edges.push(
      { id: makeId("edge"), source: repeater.id, sourceSlot: "A", target: random.id, weight: 1, delaySeconds: 0 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: bh.id, weight: 45, delaySeconds: 0 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: elbow.id, weight: 20, delaySeconds: 0 },
      { id: makeId("edge"), source: random.id, sourceSlot: "branch", target: fh.id, weight: 35, delaySeconds: 0 },
      { id: makeId("edge"), source: bh.id, sourceSlot: "next", target: repeater.id, weight: 1, delaySeconds: .74 },
      { id: makeId("edge"), source: elbow.id, sourceSlot: "next", target: repeater.id, weight: 1, delaySeconds: .74 },
      { id: makeId("edge"), source: fh.id, sourceSlot: "next", target: repeater.id, weight: 1, delaySeconds: .74 },
    );
    return drill;
  }

  function matchPlayMixDrill(patterns) {
    const drill = defaultDrill("Match: Random pattern mix");
    drill.settings = { repetitions: 12, delayBetweenSets: 1.05 };
    const random = makeRandom("Choose a match pattern");
    random.x = 150; random.y = 330;
    drill.nodes.push(random);
    drill.startNodeId = random.id;
    patterns.forEach((entry, index) => {
      const node = makeDrillNode(entry.label, entry.drill.id);
      node.x = 540; node.y = 80 + index * 185;
      drill.nodes.push(node);
      drill.edges.push({
        id: makeId("edge"), source: random.id, sourceSlot: "branch", target: node.id,
        weight: entry.weight ?? 1, delaySeconds: 0,
      });
    });
    return drill;
  }

  function singleServeDrill(name, presetKey, { repetitions = 24, intervalSeconds = 1.15, varied = false } = {}) {
    const drill = defaultDrill(name);
    drill.settings = { repetitions, delayBetweenSets: intervalSeconds };
    const serve = presetServe(drill, presetKey, null, varied);
    serve.x = 180; serve.y = 300;
    drill.nodes.push(serve);
    drill.startNodeId = serve.id;
    return drill;
  }

  function serveFollowUpDrill(name, serveKey, shotKeys, {
    serveLabel = null,
    shotLabels = [],
    repetitions = 12,
    receiveSeconds = 1.05,
    rallySeconds = .8,
    varied = true,
  } = {}) {
    const drill = defaultDrill(name);
    drill.settings = { repetitions, delayBetweenSets: receiveSeconds };
    const serve = presetServe(drill, serveKey, serveLabel, varied);
    const shots = shotKeys.map((key, index) => (varied ? variedPresetShot : presetShot)(drill, key, shotLabels[index] || null));
    const nodes = [serve, ...shots];
    layoutSequence(nodes);
    drill.nodes.push(...nodes);
    drill.startNodeId = serve.id;
    nodes.slice(0, -1).forEach((node, index) => {
      drill.edges.push({
        id: makeId("edge"), source: node.id, sourceSlot: "next", target: nodes[index + 1].id,
        weight: 1, delaySeconds: index === 0 ? receiveSeconds : rallySeconds,
      });
    });
    return drill;
  }

  function randomServeDrill(name, choices, {
    repetitions = 24,
    intervalSeconds = 1.15,
    randomLabel = "Read the serve",
  } = {}) {
    const drill = defaultDrill(name);
    drill.settings = { repetitions, delayBetweenSets: intervalSeconds };
    const random = makeRandom(randomLabel);
    random.x = 140; random.y = 330;
    drill.nodes.push(random);
    drill.startNodeId = random.id;
    choices.forEach((choice, index) => {
      const serve = presetServe(drill, choice.key, choice.label || null, true);
      serve.x = 520; serve.y = 90 + index * 220;
      drill.nodes.push(serve);
      drill.edges.push({
        id: makeId("edge"), source: random.id, sourceSlot: "branch", target: serve.id,
        weight: choice.weight ?? 1, delaySeconds: 0,
      });
    });
    return drill;
  }

  function mixedServeThirdBallDrill() {
    const drill = defaultDrill("Serve receive: Mixed serve + random third ball");
    drill.settings = { repetitions: 15, delayBetweenSets: 1.05 };
    const serveChoice = makeRandom("Choose serve family");
    serveChoice.x = 100; serveChoice.y = 330;
    const serves = [
      presetServe(drill, "shortBackspinBackhand", "Short backspin · backhand", true),
      presetServe(drill, "shortNoSpinMiddle", "Short no-spin · middle", true),
      presetServe(drill, "fastLongTopspinBackhand", "Fast long topspin · backhand", true),
    ];
    serves.forEach((serve, index) => { serve.x = 430; serve.y = 80 + index * 245; });
    const thirdBall = makeRandom("Third ball placement");
    thirdBall.x = 770; thirdBall.y = 330;
    const shots = [
      variedPresetShot(drill, "topspinBackhand", "Third ball · backhand"),
      variedPresetShot(drill, "topspinElbow", "Third ball · elbow"),
      variedPresetShot(drill, "topspinForehand", "Third ball · forehand"),
    ];
    shots.forEach((shot, index) => { shot.x = 1110; shot.y = 80 + index * 245; });
    drill.nodes.push(serveChoice, ...serves, thirdBall, ...shots);
    drill.startNodeId = serveChoice.id;
    drill.edges.push(
      ...serves.map((serve, index) => ({ id: makeId("edge"), source: serveChoice.id, sourceSlot: "branch", target: serve.id, weight: [3,2,2][index], delaySeconds: 0 })),
      ...serves.map(serve => ({ id: makeId("edge"), source: serve.id, sourceSlot: "next", target: thirdBall.id, weight: 1, delaySeconds: 1.05 })),
      ...shots.map((shot, index) => ({ id: makeId("edge"), source: thirdBall.id, sourceSlot: "branch", target: shot.id, weight: [3,2,3][index], delaySeconds: 0 })),
    );
    return drill;
  }

  function serveCombinationDrill(patterns) {
    const drill = defaultDrill("Serve receive: Combination mix");
    drill.settings = { repetitions: 12, delayBetweenSets: 1.15 };
    const random = makeRandom("Choose a serve + follow-up pattern");
    random.x = 130; random.y = 330;
    drill.nodes.push(random);
    drill.startNodeId = random.id;
    patterns.forEach((entry, index) => {
      const node = makeDrillNode(entry.label, entry.drill.id);
      node.x = 540; node.y = 100 + index * 210;
      drill.nodes.push(node);
      drill.edges.push({ id: makeId("edge"), source: random.id, sourceSlot: "branch", target: node.id, weight: entry.weight ?? 1, delaySeconds: 0 });
    });
    return drill;
  }

  function trainingStage(drill, pathId, stageNumber, title, goal, focus, target) {
    drill.training = { pathId, stageNumber, title, goal, focus, target };
    drill.description = goal;
    return drill;
  }

  function makeSampleLibrary() {
    // Common coaching patterns: alternating FH/BH, 2-2, Falkenberg/two-one,
    // systematic side-to-side footwork, semi-random placement, and three-spot
    // random work. Shot presets are also exposed as simple repeatable drills.
    const alternating = sequenceDrill(
      "Drill: Forehand / backhand alternating",
      ["topspinForehand", "topspinBackhand"],
      { repetitions: 18, intervalSeconds: .78, labels: ["Forehand", "Backhand"] }
    );
    const twoTwo = sequenceDrill(
      "Drill: 2-2 forehand / backhand",
      ["topspinForehand", "topspinForehand", "topspinBackhand", "topspinBackhand"],
      { repetitions: 10, intervalSeconds: .76, labels: ["Forehand 1", "Forehand 2", "Backhand 1", "Backhand 2"] }
    );
    const falkenberg = sequenceDrill(
      "Drill: Falkenberg",
      ["topspinBackhand", "topspinBackhand", "topspinForehand"],
      { repetitions: 12, intervalSeconds: .82, labels: ["Backhand", "Pivot forehand", "Wide forehand"] }
    );
    const threePoint = sequenceDrill(
      "Drill: Three-point footwork",
      ["topspinBackhand", "topspinElbow", "topspinForehand"],
      { repetitions: 14, intervalSeconds: .8, labels: ["Backhand", "Elbow", "Forehand"] }
    );
    const forehandHalf = sequenceDrill(
      "Drill: Forehand half-table footwork",
      ["middleForehandTopspin", "topspinForehand"],
      { repetitions: 18, intervalSeconds: .8, labels: ["Middle forehand", "Wide forehand"] }
    );
    const backhandHalf = sequenceDrill(
      "Drill: Backhand half-table footwork",
      ["middleBackhandTopspin", "topspinBackhand"],
      { repetitions: 18, intervalSeconds: .8, labels: ["Middle backhand", "Wide backhand"] }
    );
    const bhRandomFh = backhandRandomForehandDrill();
    const fhBhRandom = forehandBackhandRandomDrill();
    const threeSpots = randomDrill("Drill: Three spots random", [
      { key: "topspinBackhand", label: "Backhand" },
      { key: "topspinElbow", label: "Elbow" },
      { key: "topspinForehand", label: "Forehand" },
    ], { repetitions: 36, intervalSeconds: .78, randomLabel: "Backhand · elbow · forehand" });
    const spinSwitch = sequenceDrill(
      "Drill: Topspin / backspin switching",
      ["heavyTopspin", "backspinCenter"],
      { repetitions: 16, intervalSeconds: .9, labels: ["Heavy topspin", "Backspin"], varied: true }
    );
    const backspinCorners = sequenceDrill(
      "Drill: Backspin corners",
      ["backspinBackhand", "backspinForehand"],
      { repetitions: 18, intervalSeconds: .92, labels: ["Backspin · backhand", "Backspin · forehand"], varied: true }
    );
    const backhandPushConsistency = singleShotDrill(
      "Push: Backhand consistency",
      "deepBackspinBackhand",
      { repetitions: 36, intervalSeconds: .95 }
    );
    const alternatingPushes = sequenceDrill(
      "Push: Forehand / backhand alternating",
      ["deepBackspinForehand", "deepBackspinBackhand"],
      { repetitions: 18, intervalSeconds: .95, labels: ["Forehand push", "Backhand push"], varied: true }
    );
    const randomPushPlacement = randomDrill("Push: Random placement", [
      { key: "deepBackspinBackhand", label: "Push · backhand", weight: 3 },
      { key: "deepBackspinCenter", label: "Push · middle", weight: 2 },
      { key: "deepBackspinForehand", label: "Push · forehand", weight: 3 },
    ], { repetitions: 36, intervalSeconds: .95, randomLabel: "Read the push placement" });
    const fastDeepRandom = randomDrill("Drill: Fast deep random", [
      { key: "fastDeepBackhand", label: "Deep backhand" },
      { key: "fastDeepCenter", label: "Deep elbow" },
      { key: "fastDeepForehand", label: "Deep forehand" },
    ], { repetitions: 30, intervalSeconds: .72, randomLabel: "Fast deep · three spots" });
    const variableTopspin = sequenceDrill(
      "Drill: Variable topspin rally",
      ["topspinElbow"],
      { repetitions: 36, intervalSeconds: .8, labels: ["Variable topspin"], varied: true }
    );
    const variableShortReceive = randomDrill("Drill: Variable short receive", [
      { key: "shortBackspinBackhand", label: "Variable short · backhand" },
      { key: "shortBackspinForehand", label: "Variable short · forehand" },
    ], { repetitions: 30, intervalSeconds: .95, randomLabel: "Variable short underspin" });

    const forehandLoop1 = trainingStage(
      singleShotDrill("Learn FH loop 1: Find the contact", "topspinForehand", { repetitions: 36, intervalSeconds: .92 }),
      "forehand-loop", 1, "Find the contact",
      "Groove a relaxed forehand loop against one predictable topspin ball.",
      "Let the ball come into your strike zone; brush forward and up without forcing the pace.",
      "Land 8 of 10 loops with balanced recovery."
    );
    const forehandLoop2 = trainingStage(
      sequenceDrill("Learn FH loop 2: Move then loop", ["middleForehandTopspin", "topspinForehand"], {
        repetitions: 18, intervalSeconds: .88, labels: ["Forehand from middle", "Wide forehand"]
      }),
      "forehand-loop", 2, "Move then loop",
      "Keep the same stroke while moving between middle and wide forehand.",
      "Move your feet before the backswing and recover after every ball.",
      "Complete 5 clean two-ball sequences without reaching."
    );
    const forehandLoop3 = trainingStage(
      randomDrill("Learn FH loop 3: Read the placement", [
        { key: "middleForehandTopspin", label: "Forehand from middle", weight: 2 },
        { key: "topspinForehand", label: "Wide forehand", weight: 2 },
        { key: "deepTopspinForehand", label: "Deep wide forehand", weight: 1 },
      ], { repetitions: 36, intervalSeconds: .86, randomLabel: "Read middle, wide or deep" }),
      "forehand-loop", 3, "Read the placement",
      "Adjust the forehand loop to uncertain placement and depth.",
      "Read the bounce first, then choose your distance from the ball.",
      "Land 7 of 10 loops without losing your ready position."
    );
    const forehandLoop4 = trainingStage(
      sequenceDrill("Learn FH loop 4: Build the rally", ["middleForehandTopspin", "topspinForehand", "deepTopspinForehand"], {
        repetitions: 12, intervalSeconds: .82, labels: ["Control from middle", "Move wide", "Pressure deep"], varied: true
      }),
      "forehand-loop", 4, "Build the rally",
      "Link controlled and stronger forehand loops in a three-ball pattern.",
      "Stay relaxed on ball one; add quality only after you are in position.",
      "Complete 4 full patterns with all three balls on the table."
    );

    const forehandOpening1 = trainingStage(
      singleShotDrill("Learn FH opening 1: Lift backspin", "backspinForehand", { repetitions: 32, intervalSeconds: 1.05 }),
      "forehand-opening", 1, "Lift backspin",
      "Learn the upward contact needed to open against a predictable backspin ball.",
      "Start below the ball, brush thinly, and give yourself net clearance.",
      "Land 7 of 10 openings beyond the middle of the table."
    );
    const forehandOpening2 = trainingStage(
      sequenceDrill("Learn FH opening 2: Handle heavier push", ["deepBackspinForehand"], {
        repetitions: 32, intervalSeconds: 1.02, labels: ["Deep heavy push"], varied: true
      }),
      "forehand-opening", 2, "Handle a heavier push",
      "Open against deeper, heavier backspin with controlled variation.",
      "Use more legs and upward acceleration instead of swinging harder forward.",
      "Land 7 of 10 openings with safe net clearance."
    );
    const forehandOpening3 = trainingStage(
      randomDrill("Learn FH opening 3: Find the ball", [
        { key: "deepBackspinCenter", label: "Push to middle", weight: 2 },
        { key: "deepBackspinForehand", label: "Push to forehand", weight: 3 },
        { key: "backspinForehand", label: "Shorter forehand push", weight: 2 },
      ], { repetitions: 32, intervalSeconds: 1, randomLabel: "Read push depth and placement" }),
      "forehand-opening", 3, "Find the ball",
      "Move into position and open against changing push depth and placement.",
      "Choose the contact point before committing to the swing.",
      "Land 6 of 10 openings while staying balanced."
    );
    const forehandOpening4 = trainingStage(
      sequenceDrill("Learn FH opening 4: Opening plus next ball", ["deepBackspinForehand", "topspinForehand", "deepTopspinForehand"], {
        repetitions: 12, intervalSeconds: .9, labels: ["Open against push", "Recover for block", "Continue with pressure"], varied: true
      }),
      "forehand-opening", 4, "Opening plus next ball",
      "Recover after the opening and continue the topspin rally.",
      "Finish the opening in balance; expect the next ball immediately.",
      "Complete 4 full three-ball patterns."
    );

    const backhandFlip1 = trainingStage(
      singleShotDrill("Learn BH flip 1: Meet the short ball", "shortBackspinBackhand", { repetitions: 30, intervalSeconds: 1.08 }),
      "backhand-flip", 1, "Meet the short ball",
      "Build a compact backhand flip against one predictable short backspin feed.",
      "Step in early, keep the wrist relaxed, and contact the ball near the top of the bounce.",
      "Land 6 of 10 flips and recover behind the table."
    );
    const backhandFlip2 = trainingStage(
      sequenceDrill("Learn BH flip 2: Adjust to variation", ["shortBackspinBackhand"], {
        repetitions: 30, intervalSeconds: 1.04, labels: ["Variable short backspin"], varied: true
      }),
      "backhand-flip", 2, "Adjust to variation",
      "Keep the flip compact while short-ball depth, spin, and placement vary slightly.",
      "Move the racket to the ball; do not lengthen the swing when the feed changes.",
      "Land 6 of 10 flips without getting stuck over the table."
    );
    const backhandFlip3 = trainingStage(
      randomDrill("Learn BH flip 3: Read spin and position", [
        { key: "shortBackspinBackhand", label: "Short backspin to backhand", weight: 3 },
        { key: "shortNoSpin", label: "Short no-spin to middle", weight: 2 },
      ], { repetitions: 30, intervalSeconds: 1.02, randomLabel: "Read backspin or no-spin" }),
      "backhand-flip", 3, "Read spin and position",
      "Choose the racket angle and acceleration for short backspin or no-spin.",
      "Read the bounce: lift backspin, drive more through no-spin.",
      "Make the correct adjustment on 7 of 10 balls."
    );
    const backhandFlip4 = trainingStage(
      openingToRandomRecoveryDrill("Learn BH flip 4: Flip and recover", "shortBackspinBackhand", [
        { key: "deepTopspinBackhand", label: "Recover to backhand", weight: 2 },
        { key: "deepTopspinForehand", label: "Recover to forehand", weight: 2 },
      ], { repetitions: 14, intervalSeconds: .9, randomLabel: "Recover to either corner" }),
      "backhand-flip", 4, "Flip and recover",
      "Recover from the table after the flip and play the next topspin ball.",
      "Push out after contact, regain your ready position, then read the corner.",
      "Complete 5 flip-plus-recovery patterns."
    );

    const forehandFlickRecovery = openingToRandomRecoveryDrill(
      "Match: Short forehand underspin → wide recovery",
      "shortBackspinForehand",
      [
        { key: "deepTopspinBackhand", label: "Long wide topspin · backhand", weight: 1 },
        { key: "deepTopspinForehand", label: "Long wide topspin · forehand", weight: 1 },
      ],
      { randomLabel: "Recover to either wide corner" }
    );
    const backhandFlickForehandRecovery = sequenceDrill(
      "Match: Short backhand underspin → forehand recovery",
      ["shortBackspinBackhand", "deepTopspinForehand", "deepTopspinForehand"],
      { repetitions: 12, intervalSeconds: .86, labels: ["Short backhand underspin", "Wide forehand recovery 1", "Wide forehand recovery 2"], varied: true }
    );
    const shortReceiveRandom = shortReceiveRandomAttackDrill();
    const backhandSwitch = backhandExchangeSwitchDrill();
    const weightedRally = weightedMatchRallyDrill();
    const matchMix = matchPlayMixDrill([
      { drill: forehandFlickRecovery, label: "FH flick + recovery", weight: 2 },
      { drill: backhandFlickForehandRecovery, label: "BH flick + FH recovery", weight: 2 },
      { drill: shortReceiveRandom, label: "Short receive + random attack", weight: 3 },
      { drill: backhandSwitch, label: "Backhand exchange + switch", weight: 3 },
      { drill: weightedRally, label: "Weighted rally", weight: 4 },
    ]);

    const serveShortBackhand = singleServeDrill("Serve: Short backspin to backhand", "shortBackspinBackhand", { varied: true });
    const serveShortForehand = singleServeDrill("Serve: Short backspin to forehand", "shortBackspinForehand", { varied: true });
    const serveNoSpin = singleServeDrill("Serve: Short no-spin to middle", "shortNoSpinMiddle", { varied: true });
    const serveFastLong = singleServeDrill("Serve: Fast long topspin to backhand", "fastLongTopspinBackhand", { repetitions: 20, intervalSeconds: 1.05, varied: true });
    const backspinThirdBall = serveFollowUpDrill(
      "Serve receive: Short backspin → third-ball attack",
      "shortBackspinBackhand",
      ["topspinElbow", "deepTopspinForehand"],
      { serveLabel: "Short backspin serve", shotLabels: ["Third ball to elbow", "Follow wide forehand"] }
    );
    const fastLongPressure = serveFollowUpDrill(
      "Serve receive: Fast long → backhand pressure",
      "fastLongTopspinBackhand",
      ["topspinBackhand", "topspinElbow"],
      { serveLabel: "Fast long serve", shotLabels: ["Backhand pressure", "Switch to elbow"], receiveSeconds: .95 }
    );
    const spinRecognition = randomServeDrill("Serve receive: Backspin / no-spin recognition", [
      { key: "shortBackspinBackhand", label: "Short backspin", weight: 1 },
      { key: "shortNoSpinMiddle", label: "Short no-spin", weight: 1 },
    ], { randomLabel: "Read backspin or no-spin" });
    const lengthRecognition = randomServeDrill("Serve receive: Short or fast-long random", [
      { key: "shortBackspinForehand", label: "Short backspin · forehand", weight: 2 },
      { key: "shortNoSpinMiddle", label: "Short no-spin · middle", weight: 2 },
      { key: "fastLongTopspinBackhand", label: "Fast long topspin · backhand", weight: 1 },
      { key: "fastLongTopspinForehand", label: "Fast long topspin · forehand", weight: 1 },
    ], { randomLabel: "Read length, spin and placement" });
    const mixedServeThirdBall = mixedServeThirdBallDrill();
    const serveCombination = serveCombinationDrill([
      { drill: backspinThirdBall, label: "Backspin + third ball", weight: 3 },
      { drill: fastLongPressure, label: "Fast long + pressure", weight: 2 },
      { drill: spinRecognition, label: "Backspin / no-spin", weight: 2 },
      { drill: mixedServeThirdBall, label: "Mixed serve + random third ball", weight: 3 },
    ]);

    const shotDrills = [
      singleShotDrill("Shot: No-spin center", "noSpinCenter"),
      singleShotDrill("Shot: Short no-spin", "shortNoSpin", { intervalSeconds: .9 }),
      singleShotDrill("Shot: Short underspin to forehand", "shortBackspinForehand", { intervalSeconds: .95 }),
      singleShotDrill("Shot: Short underspin to backhand", "shortBackspinBackhand", { intervalSeconds: .95 }),
      singleShotDrill("Shot: Topspin to forehand", "topspinForehand"),
      singleShotDrill("Shot: Topspin to backhand", "topspinBackhand"),
      singleShotDrill("Shot: Long wide topspin to forehand", "deepTopspinForehand", { intervalSeconds: .76 }),
      singleShotDrill("Shot: Long wide topspin to backhand", "deepTopspinBackhand", { intervalSeconds: .76 }),
      singleShotDrill("Shot: Topspin to elbow", "topspinElbow"),
      singleShotDrill("Shot: Heavy topspin center", "heavyTopspin", { intervalSeconds: .85 }),
      singleShotDrill("Shot: Backspin center", "backspinCenter", { intervalSeconds: .95 }),
      singleShotDrill("Shot: Fast deep center", "fastDeepCenter", { intervalSeconds: .72 }),
    ];

    const drills = [
        alternating,
        twoTwo,
        falkenberg,
        threePoint,
        forehandHalf,
        backhandHalf,
        bhRandomFh,
        fhBhRandom,
        threeSpots,
        spinSwitch,
        backspinCorners,
        backhandPushConsistency,
        alternatingPushes,
        randomPushPlacement,
        fastDeepRandom,
        variableTopspin,
        variableShortReceive,
        forehandLoop1,
        forehandLoop2,
        forehandLoop3,
        forehandLoop4,
        forehandOpening1,
        forehandOpening2,
        forehandOpening3,
        forehandOpening4,
        backhandFlip1,
        backhandFlip2,
        backhandFlip3,
        backhandFlip4,
        forehandFlickRecovery,
        backhandFlickForehandRecovery,
        shortReceiveRandom,
        backhandSwitch,
        weightedRally,
        matchMix,
        serveShortBackhand,
        serveShortForehand,
        serveNoSpin,
        serveFastLong,
        backspinThirdBall,
        fastLongPressure,
        spinRecognition,
        lengthRecognition,
        mixedServeThirdBall,
        serveCombination,
        ...shotDrills,
      ];
    for (const drill of drills) {
      drill.settings.delayBetweenSets = 0;
      for (const edge of drill.edges) {
        edge.timingMode = "adaptive";
        edge.autoSpeedPct = 100;
      }
    }
    return { drills };
  }


  const BUILT_IN_FOLDER_DEFS = Object.freeze([
    { id: "builtin-skill-practice", name: "Skill practice", parentId: "builtin-root" },
    { id: "builtin-shots", name: "Shots", parentId: "builtin-root" },
    { id: "builtin-serve-receive", name: "Serve / receive", parentId: "builtin-root" },
    { id: "builtin-footwork", name: "Footwork", parentId: "builtin-root" },
    { id: "builtin-placement", name: "Placement", parentId: "builtin-root" },
    { id: "builtin-spin", name: "Spin", parentId: "builtin-root" },
    { id: "builtin-random", name: "Random / match-like", parentId: "builtin-root" },
  ]);

  const BUILT_IN_FOLDER_BY_NAME = Object.freeze({
    "Drill: Forehand / backhand alternating": "builtin-footwork",
    "Drill: 2-2 forehand / backhand": "builtin-footwork",
    "Drill: Falkenberg": "builtin-footwork",
    "Drill: Three-point footwork": "builtin-footwork",
    "Drill: Forehand half-table footwork": "builtin-footwork",
    "Drill: Backhand half-table footwork": "builtin-footwork",
    "Drill: Backhand + random forehand": "builtin-placement",
    "Drill: Forehand, backhand, random": "builtin-placement",
    "Drill: Three spots random": "builtin-random",
    "Drill: Topspin / backspin switching": "builtin-spin",
    "Drill: Backspin corners": "builtin-spin",
    "Push: Backhand consistency": "builtin-spin",
    "Push: Forehand / backhand alternating": "builtin-spin",
    "Push: Random placement": "builtin-spin",
    "Drill: Fast deep random": "builtin-random",
    "Drill: Variable topspin rally": "builtin-random",
    "Drill: Variable short receive": "builtin-random",
    "Match: Short forehand underspin → wide recovery": "builtin-random",
    "Match: Short backhand underspin → forehand recovery": "builtin-random",
    "Match: Short receive → random long attack": "builtin-random",
    "Match: Backhand exchange → switch": "builtin-random",
    "Match: Weighted rally": "builtin-random",
    "Match: Random pattern mix": "builtin-random",
    "Shot: No-spin center": "builtin-shots",
    "Shot: Short no-spin": "builtin-shots",
    "Shot: Short underspin to forehand": "builtin-shots",
    "Shot: Short underspin to backhand": "builtin-shots",
    "Shot: Topspin to forehand": "builtin-shots",
    "Shot: Topspin to backhand": "builtin-shots",
    "Shot: Long wide topspin to forehand": "builtin-shots",
    "Shot: Long wide topspin to backhand": "builtin-shots",
    "Shot: Topspin to elbow": "builtin-shots",
    "Shot: Heavy topspin center": "builtin-shots",
    "Shot: Backspin center": "builtin-shots",
    "Shot: Fast deep center": "builtin-shots",
  });

  function builtInDisplayName(name) {
    return String(name || "").replace(/^(?:Drill|Shot|Match|Push|Serve receive|Serve):\s*/, "");
  }

  function stableBuiltInId(name) {
    const slug = builtInDisplayName(name)
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-+|-+$/g, "")
      .slice(0, 72) || "drill";
    return `builtin-${slug}`;
  }

  function makeBuiltInCatalog() {
    const sample = makeSampleLibrary();
    const stableIds = new Map(sample.drills.map(drill => [drill.id, stableBuiltInId(drill.name)]));
    const drills = sample.drills.map(drill => {
      drill.id = stableIds.get(drill.id);
      drill.libraryFolderId = drill.training ? "builtin-skill-practice" : BUILT_IN_FOLDER_BY_NAME[drill.name]
        || (/^Serve(?: receive)?:/.test(drill.name) ? "builtin-serve-receive" : "builtin-random");
      drill.builtIn = true;
      drill.settings.delayBetweenSets = 0;
      for (const edge of drill.edges) {
        edge.timingMode = "adaptive";
        edge.autoSpeedPct = 100;
      }
      const folderName = BUILT_IN_FOLDER_DEFS.find(folder => folder.id === drill.libraryFolderId)?.name || "Training";
      const hasShotVariation = drill.nodes.some(node => isBallNode(node) && node.variation?.enabled);
      const matchLike = drill.name.startsWith("Match:") || drill.name.startsWith("Serve receive:");
      drill.tags = [...new Set([folderName.toLowerCase(), matchLike ? "match-like" : "training"].filter(Boolean))];
      drill.description = drill.description || (matchLike
        ? "Match-like robot pattern with realistic placement, shot and timing variation."
        : drill.name.startsWith("Serve:")
          ? "Modeled serve feed with controlled variation through three flight segments."
        : folderName === "Shots"
          ? "Repeatable single-shot feed for technique and calibration-aware practice."
          : hasShotVariation
            ? `${folderName} training pattern with controlled physical shot variation.`
            : `${folderName} training pattern from the built-in library.`);
      for (const node of drill.nodes || []) {
        if (node.type === "drill" && stableIds.has(node.referencedDrillId)) node.referencedDrillId = stableIds.get(node.referencedDrillId);
      }
      return drill;
    });
    const alternating = drills.find(drill => drill.name === "Drill: Forehand / backhand alternating");
    return {
      version: DEFAULT_LIBRARY_VERSION,
      folders: BUILT_IN_FOLDER_DEFS.map(folder => ({ ...folder })),
      drills,
      defaultDrillId: alternating?.id ?? drills[0]?.id ?? null,
    };
  }

  const TRAINING_PATHS = Object.freeze([
    Object.freeze({
      id: "forehand-loop",
      name: "Forehand loop",
      description: "Build a reliable loop against topspin, then add movement and placement reading.",
      accent: "#62a8ff",
    }),
    Object.freeze({
      id: "forehand-opening",
      name: "Forehand opening",
      description: "Learn to lift backspin and recover for the next attacking ball.",
      accent: "#ff9466",
    }),
    Object.freeze({
      id: "backhand-flip",
      name: "Backhand flip",
      description: "Develop a compact short-ball attack and recover into the rally.",
      accent: "#b58cff",
    }),
  ]);

  function sanitizeCustomSkill(raw) {
    const id = String(raw?.id || makeId("skill"));
    const aiHistory = (Array.isArray(raw?.aiHistory) ? raw.aiHistory : []).slice(-12).map(turn => ({
      userRequest: String(turn?.userRequest || "").slice(0, 2000),
      assistantOutput: turn?.assistantOutput && typeof turn.assistantOutput === "object" ? JSON.parse(JSON.stringify(turn.assistantOutput)) : null,
      feasibility: turn?.feasibility && typeof turn.feasibility === "object" ? JSON.parse(JSON.stringify(turn.feasibility)) : null,
      createdAt: String(turn?.createdAt || new Date().toISOString()),
    }));
    return {
      id,
      name: String(raw?.name || "My skill").trim().slice(0, 90) || "My skill",
      description: String(raw?.description || "").trim().slice(0, 600),
      accent: /^#[0-9a-f]{6}$/i.test(String(raw?.accent || "")) ? String(raw.accent) : "#55c98c",
      userOwned: true,
      createdAt: String(raw?.createdAt || new Date().toISOString()),
      updatedAt: String(raw?.updatedAt || new Date().toISOString()),
      aiHistory,
    };
  }

  function availableTrainingPaths() {
    return [...TRAINING_PATHS, ...(library?.skills || []).map(sanitizeCustomSkill)];
  }

  function saveCustomSkillProposal(proposal, existingId = null) {
    if (!proposal || typeof proposal !== "object") throw new Error("The AI skill proposal is missing.");
    const stages = Array.isArray(proposal.stages) ? proposal.stages : [];
    if (!stages.length || stages.length > 36) throw new Error("A skill must contain 1 to 36 practice drills.");
    const prior = existingId ? library.skills.find(skill => skill.id === existingId) : null;
    if (existingId && !prior) throw new Error("That custom skill no longer exists.");
    const skillId = prior?.id || makeId("skill");
    const cleanSkill = sanitizeCustomSkill({
      ...proposal,
      id: skillId,
      createdAt: prior?.createdAt || new Date().toISOString(),
      updatedAt: new Date().toISOString(),
    });
    const allIds = new Set([...(builtInCatalog?.drills || []).map(item => item.id), ...library.drills.filter(item => item.customSkillId !== skillId).map(item => item.id)]);
    const cleanDrills = stages.map((stage, index) => {
      const raw = stage?.drill;
      const check = validateDrill(raw);
      if (!check.valid) throw new Error(`Step ${index + 1}: ${check.errors[0]}`);
      const clean = sanitizeDrill(raw, allIds);
      clean.id = makeId("skill-drill");
      clean.folderId = null;
      clean.customSkillId = skillId;
      clean.training = {
        pathId: skillId,
        stageNumber: index + 1,
        title: String(stage.title || `Step ${index + 1}`).trim().slice(0, 120),
        goal: String(stage.goal || "").trim().slice(0, 500),
        focus: String(stage.focus || "").trim().slice(0, 800),
        target: String(stage.target || "").trim().slice(0, 500),
        phaseNumber: Math.max(1, Math.min(12, Math.round(finite(stage.phaseNumber, index + 1)))),
        phaseTitle: String(stage.phaseTitle || stage.title || `Stage ${index + 1}`).trim().slice(0, 120),
        drillNumber: Math.max(1, Math.min(6, Math.round(finite(stage.drillNumber, 1)))),
        drillsInPhase: Math.max(1, Math.min(6, Math.round(finite(stage.drillsInPhase, 1)))),
      };
      allIds.add(clean.id);
      return clean;
    });
    library.drills = library.drills.filter(drill => drill.customSkillId !== skillId).concat(cleanDrills);
    library.skills = library.skills.filter(skill => skill.id !== skillId).concat(cleanSkill);
    libraryView.trainingPathId = skillId;
    libraryView.trainingStageNumber = null;
    saveLibrary();
    renderAll();
    return cleanSkill;
  }

  function materializeIntuitiveSkillProposal(source, requestedPose = null) {
    const table = library.calibration.table;
    const pose = requestedPose ? PoseCalibration.sanitizePose(requestedPose) : { x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table" };
    const planningCalibration = {
      ...library.calibration,
      pose,
      placementMode: pose.placement === "floor" || pose.placement === "other" ? "ground" : "table",
    };
    const bounds = novaFeasibleBounds(planningCalibration);
    const range = (value, fallback) => Array.isArray(value) && value.length === 2 ? value.map(Number) : fallback;
    const inside = (value, interval, tolerance = 1e-6) => value >= interval[0] - tolerance && value <= interval[1] + tolerance;
    const reports = [];
    const resolvedStages = [];
    let practiceNumber = 0;
    for (let phaseIndex = 0; phaseIndex < source.stages.length; phaseIndex += 1) {
      const phase = source.stages[phaseIndex];
      for (let drillIndex = 0; drillIndex < phase.drills.length; drillIndex += 1) {
        const spec = phase.drills[drillIndex];
        practiceNumber += 1;
        const nodes = [];
        for (let ballIndex = 0; ballIndex < spec.balls.length; ballIndex += 1) {
          const ball = spec.balls[ballIndex];
          const outcome = {
            depthCm: range(ball.outcome?.depthCm, [65, 105]), lateralCm: range(ball.outcome?.lateralCm, [-10, 10]),
            speedMps: range(ball.outcome?.speedMps, [5, 7]), spinRps: range(ball.outcome?.spinRps, [0, 15]),
            netClearanceCm: range(ball.outcome?.netClearanceCm, [7, 15]),
          };
          const centers = Object.fromEntries(Object.entries(outcome).map(([key, values]) => [key, (values[0] + values[1]) / 2]));
          const target = { x: table.length / 2 + centers.depthCm / 100, y: centers.lateralCm / 100 };
          const aimGuess = Math.atan2(target.y, Math.max(.2, target.x - .39)) * 180 / Math.PI;
          const options = { serve: ball.type === "serve", includePostBounce: ball.type === "serve" };
          const predictRaw = params => novaFeasiblePrediction(params, planningCalibration, options);
          const predictGoal = params => {
            const prediction = predictRaw(params);
            if (ball.type !== "serve") return prediction;
            return prediction?.secondBounce ? { ...prediction, landing: prediction.secondBounce } : { ...prediction, landing: null };
          };
          const seed = {
            speedMps: clamp(centers.speedMps, bounds.speed[0], bounds.speed[1], 6),
            spinRps: clamp(centers.spinRps, bounds.spin[0], bounds.spin[1], 0),
            elevationDeg: ball.type === "serve" ? -16 : (centers.spinRps < -4 ? 13 : 9),
            aimDeg: clamp(aimGuess, bounds.aim[0], bounds.aim[1], 0),
          };
          const solution = DrillAdjustments.solveShotGoals(seed, {
            targetLanding: target, targetClearanceM: centers.netClearanceCm / 100,
            desiredSpeedMps: centers.speedMps, desiredSpinRps: centers.spinRps,
          }, predictGoal, {
            minSpeedMps: Math.max(bounds.speed[0], outcome.speedMps[0]), maxSpeedMps: Math.min(bounds.speed[1], outcome.speedMps[1]),
            minSpinRps: Math.max(bounds.spin[0], outcome.spinRps[0]), maxSpinRps: Math.min(bounds.spin[1], outcome.spinRps[1]),
            minElevationDeg: bounds.elevation[0], maxElevationDeg: bounds.elevation[1], minAimDeg: bounds.aim[0], maxAimDeg: bounds.aim[1],
            landingScaleM: .025, clearanceScaleM: .008, speedScaleMps: .8, spinScaleRps: 10, maxIterations: 12, maxEvaluations: 50,
          });
          const candidates = [];
          if (solution?.params) candidates.push(solution.params);
          const samples = values => [...new Set([values[0], (values[0] + values[1]) / 2, values[1]].map(value => rounded(value, 2)))];
          if (!candidates.length || !receiverPredictionValid({ type: ball.type }, predictRaw(candidates[0]))) {
            for (const speedMps of samples(outcome.speedMps)) for (const spinRps of samples(outcome.spinRps)) {
              for (const elevationDeg of (ball.type === "serve" ? [-20,-18,-16,-14,-10,-6,-2,4] : [-12,-4,4,10,16,22,28])) {
                for (const aimDeg of [aimGuess-8,aimGuess-4,aimGuess,aimGuess+4,aimGuess+8]) candidates.push({speedMps,spinRps,elevationDeg,aimDeg});
              }
            }
          }
          let best = null;
          for (const params of candidates) {
            const prediction = predictRaw(params); const landing = receiverLanding(prediction, ball.type === "serve");
            if (!landing || !Number.isFinite(prediction?.net?.clearanceM)) continue;
            const actual = { depthCm:(landing.x-table.length/2)*100, lateralCm:landing.y*100, speedMps:params.speedMps, spinRps:params.spinRps, netClearanceCm:prediction.net.clearanceM*100 };
            const score = Object.entries(actual).reduce((sum,[key,value]) => sum + ((value-centers[key]) / Math.max(1,outcome[key][1]-outcome[key][0])) ** 2, 0);
            const feasible = receiverPredictionValid({ type: ball.type }, prediction) && Object.entries(actual).every(([key,value]) => inside(value,outcome[key], key === "netClearanceCm" ? .15 : .05));
            if (!best || (feasible && !best.feasible) || feasible === best.feasible && score < best.score) best = { params, prediction, actual, score, feasible };
          }
          const report = { stage:phaseIndex+1, drill:drillIndex+1, ball:ballIndex+1, id:String(ball.id||`ball-${ballIndex+1}`), label:String(ball.label||`Ball ${ballIndex+1}`), requested:outcome, feasible:Boolean(best?.feasible), nearestModeledOutcome:best?.actual||null };
          if (!best?.feasible) report.reason = best ? "No modeled Nova shot satisfies all five intuitive ranges simultaneously." : "The model found no receiver-side landing for this outcome.";
          reports.push(report);
          if (!best?.feasible) continue;
          const params = { speedMps:rounded(best.params.speedMps,2), spinRps:rounded(best.params.spinRps,1), elevationDeg:rounded(best.params.elevationDeg,1), aimDeg:rounded(best.params.aimDeg,1) };
          nodes.push({ id:String(ball.id||makeId(ball.type)), type:ball.type, label:String(ball.label||`Ball ${ballIndex+1}`), x:180+(ballIndex%4)*270, y:220+Math.floor(ballIndex/4)*210, params, variation:ShotVariation.normalizeVariation({enabled:true,placement:{depthMinCm:outcome.depthCm[0],depthMaxCm:outcome.depthCm[1],lateralMinCm:outcome.lateralCm[0],lateralMaxCm:outcome.lateralCm[1]},speed:{minMps:outcome.speedMps[0],maxMps:outcome.speedMps[1]},spin:{minRps:outcome.spinRps[0],maxRps:outcome.spinRps[1]},clearance:{minCm:outcome.netClearanceCm[0],maxCm:outcome.netClearanceCm[1]}},params,best.prediction.net.clearanceM) });
        }
        if (nodes.length === spec.balls.length) {
          const edges = nodes.slice(0,-1).map((node,index)=>({id:makeId("edge"),source:node.id,sourceSlot:"next",target:nodes[index+1].id,weight:1,delaySeconds:0,timingMode:"adaptive",autoSpeedPct:clamp(spec.adaptiveSpeedPct,50,200,100)}));
          resolvedStages.push({ title:spec.name||phase.title, goal:phase.goal, focus:phase.focus, target:phase.target, phaseTitle:phase.title, phaseNumber:phaseIndex+1, drillNumber:drillIndex+1, drillsInPhase:phase.drills.length, drill:{name:String(spec.name||phase.title),description:String(spec.description||phase.goal||""),tags:["ai-created","skill"],robotPoseReference:"base_back",robotPose:{x:0,y:0,z:0,yawDeg:0,pitchDeg:0,rollDeg:0,placement:"table"},startNodeId:nodes[0].id,settings:{repetitions:Math.max(1,Math.min(99,Math.round(finite(spec.repetitions,3)))),delayBetweenSets:0},nodes,edges} });
        }
      }
    }
    const failed = reports.filter(item => !item.feasible);
    return { valid:failed.length===0 && resolvedStages.length>0, proposal:{...source,stages:resolvedStages}, report:{valid:failed.length===0,summary:`${reports.length-failed.length}/${reports.length} proposed balls are feasible.`,shots:reports} };
  }

  function drillToIntuitivePlan(drill) {
    if (!drill) return null;
    const calibration = { ...library.calibration, pose: { ...drillPose(drill) } };
    const outcomeRange = (values, digits) => values.map(value => rounded(value, digits));
    const nodes = drill.nodes.map((node, index) => {
      const base = { id: node.id, type: node.type, label: node.label, x: node.x, y: node.y };
      if (!isBallNode(node)) {
        if (node.type === "counter") return { ...base, startCount: node.startCount, clearOnNodeIds: [...(node.clearOnNodeIds || [])] };
        if (node.type === "drill") return { ...base, referencedDrillId: node.referencedDrillId };
        return base;
      }
      const prediction = novaFeasiblePrediction(node.params, calibration, trajectoryOptionsForNode(node, true))
        || predictTrajectory(node.params, calibration, trajectoryOptionsForNode(node, true));
      const landing = receiverLanding(prediction, node.type === "serve");
      const variation = node.variation?.enabled ? ShotVariation.normalizeVariation(node.variation, node.params, prediction?.net?.clearanceM) : null;
      const placement = variation?.placement || {};
      const depth = landing ? (landing.x - prediction.table.length / 2) * 100 : 70;
      const lateral = landing ? landing.y * 100 : 0;
      const clearance = Number.isFinite(prediction?.net?.clearanceM) ? prediction.net.clearanceM * 100 : 10;
      const rectangle = Number.isFinite(placement.depthMinCm);
      return { ...base, outcome: {
        depthCm: outcomeRange(rectangle ? [placement.depthMinCm, placement.depthMaxCm] : [Math.max(0, depth - (placement.depthCm || 10)), Math.min(137, depth + (placement.depthCm || 10))], 1),
        lateralCm: outcomeRange(rectangle ? [placement.lateralMinCm, placement.lateralMaxCm] : [Math.max(-76, lateral - (placement.lateralCm || 10)), Math.min(76, lateral + (placement.lateralCm || 10))], 1),
        speedMps: outcomeRange(variation ? [variation.speed.minMps, variation.speed.maxMps] : [Math.max(1, node.params.speedMps - .5), Math.min(20, node.params.speedMps + .5)], 1),
        spinRps: outcomeRange(variation ? [variation.spin.minRps, variation.spin.maxRps] : [Math.max(-120, node.params.spinRps - 5), Math.min(120, node.params.spinRps + 5)], 1),
        netClearanceCm: outcomeRange(variation ? [variation.clearance.minCm, variation.clearance.maxCm] : [Math.max(.2, clearance - 2), Math.min(80, clearance + 2)], 1),
      } };
    });
    return {
      format: "table-tennis-robot-studio/intuitive-drill", formatVersion: 1,
      name: drill.name, description: drill.description || "", tags: [...(drill.tags || [])],
      startNodeId: drill.startNodeId, settings: JSON.parse(JSON.stringify(drill.settings || {})), nodes,
      edges: drill.edges.map(edge => ({ id:edge.id, source:edge.source, sourceSlot:edge.sourceSlot, target:edge.target, weight:edge.weight, delaySeconds:edge.delaySeconds, timingMode:edge.timingMode, autoSpeedPct:edge.autoSpeedPct })),
    };
  }

  function materializeIntuitiveDrillPlan(plan, currentDrill = null) {
    const ballNodes = plan.nodes.filter(node => isBallNodeType(node.type));
    const synthetic = { format:"table-tennis-robot-studio/skill", formatVersion:2, name:plan.name, description:plan.description || "", accent:"#55c98c", stages:[{ title:plan.name, goal:plan.description || "Playable drill", focus:"Follow the drill pattern.", target:"Complete the requested repetitions.", drills:[{ name:plan.name, description:plan.description || "", repetitions:plan.settings?.repetitions ?? 3, adaptiveSpeedPct:plan.edges?.find(edge => edge.timingMode === "adaptive")?.autoSpeedPct ?? 100, balls:ballNodes.map(node => ({ id:node.id, type:node.type, label:node.label, outcome:node.outcome })) }] }] };
    const requestedPose = currentDrill ? drillPose(currentDrill) : null;
    const resolved = ballNodes.length ? materializeIntuitiveSkillProposal(synthetic, requestedPose) : { valid:true, proposal:{stages:[]}, report:{valid:true,summary:"No ball outcomes needed trajectory solving.",shots:[]} };
    const resolvedBalls = new Map((resolved.proposal.stages[0]?.drill?.nodes || []).map(node => [node.id, node]));
    const nodes = plan.nodes.map((node, index) => {
      if (isBallNodeType(node.type)) return resolvedBalls.get(node.id) || { id:node.id, type:node.type, label:node.label, x:180+(index%4)*270, y:220+Math.floor(index/4)*210, params:{speedMps:6,spinRps:0,elevationDeg:10,aimDeg:0} };
      if (node.type === "counter") return { id:node.id, type:"counter", label:String(node.label||"Repeater"), x:finite(node.x,180+(index%4)*270), y:finite(node.y,220+Math.floor(index/4)*210), startCount:Math.max(0,Math.round(finite(node.startCount,2))), clearOnNodeIds:Array.isArray(node.clearOnNodeIds)?node.clearOnNodeIds.map(String):[] };
      if (node.type === "drill") return { id:node.id, type:"drill", label:String(node.label||"Sub-drill"), x:finite(node.x,180+(index%4)*270), y:finite(node.y,220+Math.floor(index/4)*210), referencedDrillId:String(node.referencedDrillId||"") };
      return { id:node.id, type:"random", label:String(node.label||"Random choice"), x:finite(node.x,180+(index%4)*270), y:finite(node.y,220+Math.floor(index/4)*210) };
    });
    nodes.forEach((node, index) => { if (!Number.isFinite(node.x)) node.x=180+(index%4)*270;if(!Number.isFinite(node.y))node.y=220+Math.floor(index/4)*210; });
    let edges = Array.isArray(plan.edges) ? plan.edges.map((edge,index)=>({ id:String(edge.id||`edge-${index+1}`), source:String(edge.source), sourceSlot:["next","branch","A","B"].includes(edge.sourceSlot)?edge.sourceSlot:"next", target:String(edge.target), weight:clamp(edge.weight,.01,100000,1), delaySeconds:clamp(edge.delaySeconds,0,3600,0), timingMode:edge.timingMode==="manual"?"manual":"adaptive", autoSpeedPct:clamp(edge.autoSpeedPct,50,200,100) })) : [];
    if (!edges.length && nodes.every(node => isBallNode(node))) edges = nodes.slice(0,-1).map((node,index)=>({id:makeId("edge"),source:node.id,sourceSlot:"next",target:nodes[index+1].id,weight:1,delaySeconds:0,timingMode:"adaptive",autoSpeedPct:100}));
    const sourceSettings = plan.settings || currentDrill?.settings || {};
    const drill = { id:currentDrill?.id || makeId("ai-drill"), name:String(plan.name||"AI drill").slice(0,90), description:String(plan.description||"").slice(0,600), tags:Array.isArray(plan.tags)?plan.tags.map(String).slice(0,20):[], robotPoseReference:"base_back", robotPose:currentDrill?.robotPose ? {...currentDrill.robotPose} : {x:0,y:0,z:0,yawDeg:0,pitchDeg:0,rollDeg:0,placement:"table"}, startNodeId:String(plan.startNodeId||nodes[0]?.id||""), settings:{repetitions:Math.max(0,Math.min(999999,Math.round(finite(sourceSettings.repetitions,3)))),delayBetweenSets:clamp(sourceSettings.delayBetweenSets,0,3600,0)}, nodes, edges };
    const structure = validateDrill(drill);
    const failed = resolved.report.shots.filter(item => !item.feasible);
    const report = { ...resolved.report, valid:failed.length===0&&structure.valid, summary:failed.length?resolved.report.summary:structure.valid?resolved.report.summary:`All balls are feasible, but the graph has ${structure.errors.length} structural error${structure.errors.length===1?"":"s"}.`, structureErrors:[...structure.errors] };
    return { valid:report.valid, plan, drill, portable:{format:"table-tennis-robot-studio/drill",formatVersion:1,name:drill.name,description:drill.description,createdWith:"Table Tennis Robot Studio",createdAt:new Date().toISOString(),trainingGoal:"",level:"",instructions:"",drill}, report };
  }

  function getAiFeasibilityGuide(currentDrill = null) {
    const reference = defaultDrill("AI feasibility reference");
    reference.robotPose = { ...(currentDrill ? drillPose(currentDrill) : library.calibration?.pose || drillPose(reference)) };
    const specs = [
      ["shot", "shortNoSpin"],
      ["shot", "shortBackspinBackhand"],
      ["shot", "deepBackspinCenter"],
      ["shot", "topspinElbow"],
      ["shot", "deepTopspinForehand"],
      ["shot", "deepTopspinBackhand"],
      ["serve", "shortBackspinBackhand"],
      ["serve", "shortNoSpinMiddle"],
      ["serve", "fastLongTopspinBackhand"],
    ];
    const examples = [];
    for (const [type, key] of specs) {
      const node = type === "serve" ? presetServe(reference, key, null, true) : variedPresetShot(reference, key);
      reference.nodes = [node]; reference.startNodeId = node.id; reference.edges = [];
      const plan = drillToIntuitivePlan(reference);
      const result = materializeIntuitiveDrillPlan(plan, reference);
      const planned = plan.nodes[0];
      if (result.valid && planned?.outcome) examples.push({ type, label:planned.label, outcome:planned.outcome });
    }
    return {
      basis:"Locally verified with the current saved calibration and robot pose; outcome examples only.",
      guidance:"Use these as feasible anchors. Preserve the requested placement/spin relationship, and widen ranges around a nearby anchor instead of combining unrelated extremes.",
      examples,
    };
  }

  function deleteCustomSkill(skillId) {
    const skill = library.skills.find(item => item.id === skillId);
    if (!skill) return;
    const removedIds = new Set(library.drills.filter(drill => drill.customSkillId === skillId).map(drill => drill.id));
    library.skills = library.skills.filter(item => item.id !== skillId);
    library.drills = library.drills.filter(drill => drill.customSkillId !== skillId);
    trainingProgress = { ...trainingProgress, completed: trainingProgress.completed.filter(key => !key.startsWith(`${skillId}:`)), lastPathId: trainingProgress.lastPathId === skillId ? null : trainingProgress.lastPathId };
    saveTrainingProgress();
    if (removedIds.has(library.activeDrillId)) {
      library.activeDrillSource = "builtin";
      library.activeDrillId = builtInCatalog.defaultDrillId;
    }
    libraryView.trainingPathId = null;
    libraryView.trainingStageNumber = null;
    saveLibrary(); renderAll(); toast("Skill deleted");
  }

  function trainingStages(pathId) {
    return allDrills()
      .filter(drill => drill.training?.pathId === pathId)
      .sort((a, b) => a.training.stageNumber - b.training.stageNumber);
  }

  function trainingStageKey(drill) {
    return drill?.training ? `${drill.training.pathId}:${drill.training.stageNumber}` : null;
  }

  function trainingUnitLabel(drill) {
    const training = drill?.training;
    if (!training) return "Practice";
    if (drill.customSkillId) return training.drillsInPhase > 1
      ? `Stage ${training.phaseNumber} · Drill ${training.drillNumber} of ${training.drillsInPhase}`
      : `Stage ${training.phaseNumber}`;
    return `Step ${training.stageNumber}`;
  }

  function loadTrainingProgress() {
    try {
      const parsed = JSON.parse(localStorage.getItem(TRAINING_PROGRESS_STORAGE_KEY) || "{}");
      const completed = Array.isArray(parsed?.completed) ? parsed.completed.filter(value => typeof value === "string") : [];
      return { completed: [...new Set(completed)], lastPathId: typeof parsed?.lastPathId === "string" ? parsed.lastPathId : null };
    } catch (error) {
      console.warn(`Could not load ${TRAINING_PROGRESS_STORAGE_KEY}`, error);
      return { completed: [], lastPathId: null };
    }
  }

  function saveTrainingProgress() {
    try {
      localStorage.setItem(TRAINING_PROGRESS_STORAGE_KEY, JSON.stringify(trainingProgress));
    } catch (error) {
      console.warn(`Could not save ${TRAINING_PROGRESS_STORAGE_KEY}`, error);
    }
  }

  function stageIsComplete(drill) {
    return trainingProgress.completed.includes(trainingStageKey(drill));
  }

  function setTrainingStageComplete(drill, complete) {
    const key = trainingStageKey(drill);
    if (!key) return;
    const completed = new Set(trainingProgress.completed);
    if (complete) completed.add(key);
    else completed.delete(key);
    trainingProgress = { ...trainingProgress, completed: [...completed], lastPathId: drill.training.pathId };
    saveTrainingProgress();
  }

  function allDrills() {
    return [...(builtInCatalog?.drills || []), ...(library?.drills || [])];
  }

  function isActiveBuiltIn() {
    return library?.activeDrillSource === "builtin";
  }

  function activeDrillEditable() {
    return !isActiveBuiltIn();
  }

  function setActiveDrill(source, id, { save = true } = {}) {
    const normalizedSource = source === "user" ? "user" : "builtin";
    const drill = normalizedSource === "user"
      ? library.drills.find(item => item.id === id)
      : builtInCatalog.drills.find(item => item.id === id);
    if (!drill) return false;
    library.activeDrillSource = normalizedSource;
    library.activeDrillId = drill.id;
    if (save) saveLibrary();
    return true;
  }

  function activeDrill() {
    repairLibraryIfNeeded();
    if (library.activeDrillSource === "user") return library.drills.find(d => d.id === library.activeDrillId) ?? null;
    return builtInCatalog?.drills.find(d => d.id === library.activeDrillId) ?? builtInCatalog?.drills[0] ?? library.drills[0] ?? null;
  }

  function getDrill(id) { return allDrills().find(d => d.id === id) ?? null; }
  function getNode(drill, id) { return drill?.nodes.find(n => n.id === id) ?? null; }
  function getEdge(drill, id) { return drill?.edges.find(e => e.id === id) ?? null; }
  function outgoing(drill, nodeId) { return drill.edges.filter(e => e.source === nodeId); }
  function incoming(drill, nodeId) { return drill.edges.filter(e => e.target === nodeId); }
  function edgeForSlot(drill, nodeId, slot) { return drill.edges.find(e => e.source === nodeId && e.sourceSlot === slot) ?? null; }

  function clamp(value, min, max, fallback) {
    const number = Number(value);
    if (!Number.isFinite(number)) return fallback;
    return Math.min(max, Math.max(min, number));
  }

  function finite(value, fallback = 0) {
    const number = Number(value);
    return Number.isFinite(number) ? number : fallback;
  }

  function rounded(value, digits = 0) {
    const scale = 10 ** digits;
    return Math.round((finite(value, 0) + Number.EPSILON) * scale) / scale;
  }

  function sanitizeCalibration(raw = {}) {
    const base = defaultCalibration();
    const pose = raw.pose || {};
    const test = raw.testShot || {};
    const table = raw.table || {};
    const physicsRaw = raw.physics || {};
    const physicsBase = base.physics;
    const windRaw = physicsRaw.wind || {};
    const novaRaw = raw.nova || {};
    const novaBase = base.nova;
    const guidedRaw = raw.guided || {};
    const guidedBase = base.guided;
    const rawCurve = Array.isArray(novaRaw.spinsightCurve) ? novaRaw.spinsightCurve : novaBase.spinsightCurve;
    const curveByLevel = new Map(rawCurve.map(point => [Number(point?.level), point]));
    const sanitizedCurve = novaBase.spinsightCurve.map(defaultPoint => {
      const point = curveByLevel.get(defaultPoint.level) || defaultPoint;
      return {
        level: defaultPoint.level,
        maxSpinSetting: clamp(point.maxSpinSetting, 0, 10, defaultPoint.maxSpinSetting),
        maxSpinRps: clamp(point.maxSpinRps, 0, 200, defaultPoint.maxSpinRps),
        estimated: Boolean(defaultPoint.estimated),
      };
    });
    const speedModel = LaunchModel
      ? LaunchModel.sanitizeLinearModel(novaRaw.speedModel || novaBase.speedModel)
      : { ...novaBase.speedModel, ...(novaRaw.speedModel || {}) };
    const guidedShots = Array.isArray(guidedRaw.shots) ? guidedRaw.shots.map((shot, index) => ({
      id: String(shot?.id || `cal-${index + 1}`),
      index,
      rawSpeed: clamp(shot?.rawSpeed, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, 2025),
      elevationDeg: clamp(shot?.elevationDeg, -20, 60, 10),
      distanceCm: shot?.distanceCm === null || shot?.distanceCm === "" || shot?.distanceCm === undefined ? null : finite(shot.distanceCm, null),
      netClearanceCm: shot?.netClearanceCm === null || shot?.netClearanceCm === "" || shot?.netClearanceCm === undefined ? null : finite(shot.netClearanceCm, null),
      saved: Boolean(shot?.saved),
    })) : guidedBase.shots;
    const sanitizedPose = {
      x: clamp(pose.x, -3.5, 4.2, base.pose.x),
      y: clamp(pose.y, -2, 2, base.pose.y),
      z: clamp(pose.z, -1.5, 1.2, base.pose.z),
      yawDeg: clamp(pose.yawDeg, -180, 180, base.pose.yawDeg),
      pitchDeg: clamp(pose.pitchDeg, -30, 45, base.pose.pitchDeg),
      rollDeg: clamp(pose.rollDeg, -20, 20, base.pose.rollDeg),
      placement: ["table", "floor", "other"].includes(pose.placement)
        ? pose.placement
        : "table",
    };
    return {
      geometryReference: ROBOT_GEOMETRY_REFERENCE,
      pose: sanitizedPose,
      poseSession: { ...PoseCalibration.sanitizeSession(raw.poseSession || {}, sanitizedPose), pose: sanitizedPose },
      placementMode: raw.placementMode === "ground" ? "ground" : "table",
      tableHeight: clamp(raw.tableHeight, .4, 1.2, base.tableHeight),
      table: {
        length: clamp(table.length, .5, 10, base.table.length),
        width: clamp(table.width, .3, 5, base.table.width),
        netHeight: clamp(table.netHeight, .01, 1, base.table.netHeight),
      },
      rotationType: Math.round(clamp(raw.rotationType, 0, 7, base.rotationType)),
      gravity: clamp(raw.gravity, 1, 20, base.gravity),
      timeStep: clamp(raw.timeStep, .001, .02, base.timeStep),
      maxFlightTime: clamp(raw.maxFlightTime, .5, 10, base.maxFlightTime),
      physics: {
        ballDiameterM: clamp(
          physicsRaw.ballDiameterM,
          .01,
          .1,
          physicsBase.ballDiameterM
        ),
        ballMassKg: clamp(physicsRaw.ballMassKg, .0005, .02, physicsBase.ballMassKg),
        airTemperatureC: clamp(physicsRaw.airTemperatureC, -30, 60, physicsBase.airTemperatureC),
        airPressureKpa: clamp(physicsRaw.airPressureKpa, 70, 110, physicsBase.airPressureKpa),
        dryAirGasConstant: clamp(physicsRaw.dryAirGasConstant, 250, 330, physicsBase.dryAirGasConstant),
        sutherlandMu0: clamp(physicsRaw.sutherlandMu0, 1e-6, 1e-4, physicsBase.sutherlandMu0),
        sutherlandT0: clamp(physicsRaw.sutherlandT0, 150, 500, physicsBase.sutherlandT0),
        sutherlandS: clamp(physicsRaw.sutherlandS, 1, 500, physicsBase.sutherlandS),
        dragScale: clamp(physicsRaw.dragScale, .1, 3, physicsBase.dragScale),
        magnusScale: clamp(physicsRaw.magnusScale, .1, 3, physicsBase.magnusScale),
        wind: {
          x: clamp(windRaw.x, -10, 10, physicsBase.wind.x),
          y: clamp(windRaw.y, -10, 10, physicsBase.wind.y),
          z: clamp(windRaw.z, -10, 10, physicsBase.wind.z),
        },
      },
      nova: {
        rawAtZeroSpeedLevel: clamp(novaRaw.rawAtZeroSpeedLevel, 0, 20000, novaBase.rawAtZeroSpeedLevel),
        rawPerSpeedLevel: clamp(novaRaw.rawPerSpeedLevel, .0001, 5000, novaBase.rawPerSpeedLevel),
        rawDeltaPerSpinLevel: clamp(novaRaw.rawDeltaPerSpinLevel, .0001, 5000, novaBase.rawDeltaPerSpinLevel),
        upDownAtZeroDeg: clamp(novaRaw.upDownAtZeroDeg, -100, 200, novaBase.upDownAtZeroDeg),
        upDownPerDegree: clamp(novaRaw.upDownPerDegree, .01, 30, novaBase.upDownPerDegree),
        yawDegreesPerPlacement: clamp(novaRaw.yawDegreesPerPlacement, .01, 30, novaBase.yawDegreesPerPlacement),
        spinsightCurve: sanitizedCurve,
        speedModel,
      },
      guided: {
        placement: guidedRaw.placement === "table" ? "table" : "ground",
        distanceReference: guidedRaw.placement === "table"
          ? (["net","near_edge","nozzle","base_back"].includes(guidedRaw.distanceReference) ? guidedRaw.distanceReference : guidedBase.distanceReference)
          : "base_back",
        baseBackXcm: guidedRaw.placement === "table" ? clamp(guidedRaw.baseBackXcm, -300, 300, 0) : 0,
        measurementOffsetCm: clamp(guidedRaw.measurementOffsetCm, -200, 200, guidedBase.measurementOffsetCm),
        tableHeightCm: clamp(guidedRaw.tableHeightCm, 40, 120, guidedBase.tableHeightCm),
        repeatCount: Math.round(clamp(guidedRaw.repeatCount, 1, 12, guidedBase.repeatCount)),
        elevationMinDeg: clamp(guidedRaw.elevationMinDeg, -20, 60, guidedBase.elevationMinDeg),
        elevationMaxDeg: clamp(guidedRaw.elevationMaxDeg, -20, 60, guidedBase.elevationMaxDeg),
        elevationCount: Math.round(clamp(guidedRaw.elevationCount, 2, 12, guidedBase.elevationCount)),
        speedMinRaw: Math.round(clamp(guidedRaw.speedMinRaw, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, guidedBase.speedMinRaw)),
        speedMaxRaw: Math.round(clamp(guidedRaw.speedMaxRaw, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, guidedBase.speedMaxRaw)),
        speedCount: Math.round(clamp(guidedRaw.speedCount, 2, 8, guidedBase.speedCount)),
        currentIndex: Math.max(0, Math.round(finite(guidedRaw.currentIndex, 0))),
        shots: guidedShots,
        planSignature: typeof guidedRaw.planSignature === "string" ? guidedRaw.planSignature : "",
        lastResult: guidedRaw.lastResult?.modelKind === "affine-raw-speed-v1" ? guidedRaw.lastResult : null,
      },
      testShot: {
        speedMps: clamp(test.speedMps, 1, 20, base.testShot.speedMps),
        spinRps: clamp(test.spinRps, -120, 120, base.testShot.spinRps),
        elevationDeg: clamp(test.elevationDeg, -20, 45, base.testShot.elevationDeg),
        aimDeg: clamp(test.aimDeg, -60, 60, base.testShot.aimDeg),
      },
    };
  }

  function sanitizeDrill(raw, allIds) {
    const drill = defaultDrill(String(raw?.name || "Custom drill"));
    drill.id = String(raw?.id || makeId("drill"));
    const rawNodes = Array.isArray(raw?.nodes) ? raw.nodes : [];
    drill.nodes = rawNodes
      .filter(n => ["shot", "serve", "random", "drill", "counter"].includes(n?.type))
      .map(n => {
        const common = {
          id: String(n.id || makeId(n.type)),
          type: n.type,
          label: String(n.label || n.type),
          x: clamp(n.x, 0, SURFACE_WIDTH - NODE_WIDTH, 200),
          y: clamp(n.y, MIN_NODE_Y, SURFACE_HEIGHT - 200, 200),
        };
        if (isBallNodeType(n.type)) {
          const p = n.params || {};
          const defaults = n.type === "serve"
            ? { speedMps: 5, spinRps: -8, elevationDeg: -16, aimDeg: 0 }
            : { speedMps: 6.26, spinRps: 10, elevationDeg: 10.3, aimDeg: 0 };
          common.params = {
            speedMps: clamp(p.speedMps, 1, 20, defaults.speedMps),
            spinRps: clamp(p.spinRps, -120, 120, defaults.spinRps),
            elevationDeg: clamp(p.elevationDeg, -20, 45, defaults.elevationDeg),
            aimDeg: clamp(p.aimDeg, -60, 60, defaults.aimDeg),
          };
          common.variation = n.variation?.enabled
            ? ShotVariation.normalizeVariation(n.variation, common.params)
            : null;
        } else if (n.type === "drill") {
          common.referencedDrillId = allIds.has(String(n.referencedDrillId)) ? String(n.referencedDrillId) : null;
        } else if (n.type === "counter") {
          common.startCount = Math.max(0, Math.round(finite(n.startCount, 1)));
          common.clearOnNodeIds = Array.isArray(n.clearOnNodeIds) ? n.clearOnNodeIds.map(String) : [];
        }
        return common;
      });

    const nodeIds = new Set(drill.nodes.map(n => n.id));
    drill.nodes.forEach(n => {
      if (n.type === "counter") n.clearOnNodeIds = n.clearOnNodeIds.filter(id => nodeIds.has(id) && id !== n.id);
    });

    drill.edges = (Array.isArray(raw?.edges) ? raw.edges : [])
      .filter(e => nodeIds.has(String(e.source)) && nodeIds.has(String(e.target)))
      .map(e => ({
        id: String(e.id || makeId("edge")),
        source: String(e.source),
        sourceSlot: ["next", "branch", "A", "B"].includes(e.sourceSlot) ? e.sourceSlot : "next",
        target: String(e.target),
        weight: clamp(e.weight, .01, 100000, 1),
        delaySeconds: clamp(e.delaySeconds, 0, 3600, 0),
        timingMode: e.timingMode === "adaptive" ? "adaptive" : "manual",
        autoSpeedPct: clamp(e.autoSpeedPct, 50, 200, 100),
      }));

    drill.description = String(raw?.description || "").trim().slice(0, 600);
    drill.aiHistory = (Array.isArray(raw?.aiHistory) ? raw.aiHistory : []).slice(-12).map(turn => ({
      userRequest: String(turn?.userRequest || "").slice(0, 2000),
      assistantOutput: turn?.assistantOutput && typeof turn.assistantOutput === "object" ? JSON.parse(JSON.stringify(turn.assistantOutput)) : null,
      feasibility: turn?.feasibility && typeof turn.feasibility === "object" ? JSON.parse(JSON.stringify(turn.feasibility)) : null,
      createdAt: String(turn?.createdAt || new Date().toISOString()),
    }));
    if (raw?.training && typeof raw.training === "object") {
      drill.training = {
        pathId: String(raw.training.pathId || "").slice(0, 120),
        stageNumber: Math.max(1, Math.min(36, Math.round(finite(raw.training.stageNumber, 1)))),
        title: String(raw.training.title || "Practice step").trim().slice(0, 120),
        goal: String(raw.training.goal || "").trim().slice(0, 500),
        focus: String(raw.training.focus || "").trim().slice(0, 800),
        target: String(raw.training.target || "").trim().slice(0, 500),
        phaseNumber: Math.max(1, Math.min(12, Math.round(finite(raw.training.phaseNumber, raw.training.stageNumber || 1)))),
        phaseTitle: String(raw.training.phaseTitle || raw.training.title || "Learning stage").trim().slice(0, 120),
        drillNumber: Math.max(1, Math.min(6, Math.round(finite(raw.training.drillNumber, 1)))),
        drillsInPhase: Math.max(1, Math.min(6, Math.round(finite(raw.training.drillsInPhase, 1)))),
      };
    }
    if (raw?.customSkillId) drill.customSkillId = String(raw.customSkillId).slice(0, 120);
    drill.tags = Array.isArray(raw?.tags)
      ? [...new Set(raw.tags.map(tag => String(tag).trim()).filter(Boolean))].slice(0, 20)
      : String(raw?.tags || "").split(",").map(tag => tag.trim()).filter(Boolean).slice(0, 20);
    const rawPose = raw?.robotPose || {};
    drill.robotPoseReference = "base_back";
    drill.robotPose = {
      x: clamp(rawPose.x, -3.5, 4.2, 0),
      y: clamp(rawPose.y, -2, 2, 0),
      z: clamp(rawPose.z, -1.5, 1.2, 0),
      yawDeg: clamp(rawPose.yawDeg, -180, 180, 0),
      pitchDeg: clamp(rawPose.pitchDeg, -30, 45, 0),
      rollDeg: clamp(rawPose.rollDeg, -20, 20, 0),
      placement: ["table", "floor", "other"].includes(rawPose.placement) ? rawPose.placement : "table",
    };

    const settings = raw?.settings || {};
    const repetitions = Math.round(finite(settings.repetitions, 1));
    drill.settings = {
      repetitions: repetitions <= 0 ? 0 : Math.min(999999, repetitions),
      delayBetweenSets: clamp(settings.delayBetweenSets, 0, 3600, 0),
    };
    drill.startNodeId = nodeIds.has(String(raw?.startNodeId)) ? String(raw.startNodeId) : (drill.nodes[0]?.id ?? null);
    return drill;
  }

  function sanitizeFolder(rawFolder, knownIds) {
    const id = String(rawFolder?.id || makeId("folder"));
    return {
      id,
      name: String(rawFolder?.name || "Folder").trim().slice(0, 90) || "Folder",
      parentId: knownIds.has(String(rawFolder?.parentId)) && String(rawFolder?.parentId) !== id
        ? String(rawFolder.parentId)
        : null,
    };
  }

  function sanitizeLibrary(raw) {
    if (raw?.schemaVersion !== SCHEMA_VERSION || !Array.isArray(raw.drills)) {
      throw new Error(`Unsupported drill file. Expected schemaVersion ${SCHEMA_VERSION}.`);
    }
    const rawFolders = Array.isArray(raw.folders) ? raw.folders : [];
    const folderIds = new Set(rawFolders.map(folder => String(folder?.id || "")).filter(Boolean));
    const folders = rawFolders.map(folder => sanitizeFolder(folder, folderIds));
    const validFolderIds = new Set(folders.map(folder => folder.id));
    const preliminaryIds = new Set([
      ...builtInCatalog.drills.map(drill => drill.id),
      ...raw.drills.map(d => String(d.id || makeId("drill"))),
    ]);
    const drills = raw.drills.map(d => {
      const drill = sanitizeDrill(d, preliminaryIds);
      drill.folderId = validFolderIds.has(String(d?.folderId)) ? String(d.folderId) : null;
      return drill;
    });
    const skills = (Array.isArray(raw.skills) ? raw.skills : []).map(sanitizeCustomSkill);
    const desiredSource = raw.activeDrillSource === "user" ? "user" : "builtin";
    const desiredId = String(raw.activeDrillId || "");
    const userExists = drills.some(drill => drill.id === desiredId);
    const builtInExists = builtInCatalog.drills.some(drill => drill.id === desiredId);
    const source = desiredSource === "user" && userExists ? "user" : builtInExists ? "builtin" : drills.length ? "user" : "builtin";
    const activeId = source === "user" ? (userExists ? desiredId : drills[0]?.id ?? null) : (builtInExists ? desiredId : builtInCatalog.defaultDrillId);
    return {
      schemaVersion: SCHEMA_VERSION,
      activeDrillSource: source,
      activeDrillId: activeId,
      calibration: sanitizeCalibration(raw.calibration),
      robotSettings: sanitizeRobotSettings(raw.robotSettings),
      playerModels: sanitizePlayerModels(raw.playerModels),
      activePlayerModelId: String(raw.activePlayerModelId || AdaptiveTiming.DEFAULT_PLAYER_MODEL.id),
      folders,
      drills,
      skills,
    };
  }

  function saveLibrary() {
    try {
      repairLibraryIfNeeded();
      localStorage.setItem(STORAGE_KEY, JSON.stringify(library));
      if (els.libraryStatus) {
        const builtInCount = builtInCatalog?.drills.length || 0;
        const userCount = library.drills.filter(drill => !drill.customSkillId).length;
        els.libraryStatus.textContent = `${builtInCount} built-in · ${userCount} My drill${userCount === 1 ? "" : "s"}`;
      }
    } catch (error) {
      console.warn("Could not save drill library", error);
      if (els.libraryStatus) els.libraryStatus.textContent = "Browser storage is unavailable; My drills will last only until this page closes.";
    }
  }

  function loadLibrary() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      return sanitizeLibrary(JSON.parse(raw));
    } catch (error) {
      console.warn(`Could not load ${STORAGE_KEY}`, error);
      return null;
    }
  }

  function saveLiveTuningPreference() {
    try {
      localStorage.setItem(LIVE_TUNING_STORAGE_KEY, JSON.stringify(DrillAdjustments.normalizeTuning(liveTuning)));
    } catch (error) {
      console.warn("Could not save Live tuning preference", error);
    }
  }

  function loadLiveTuningPreference() {
    try {
      const raw = localStorage.getItem(LIVE_TUNING_STORAGE_KEY);
      if (!raw) return { ...DrillAdjustments.DEFAULT_TUNING };
      return DrillAdjustments.normalizeTuning(JSON.parse(raw));
    } catch (error) {
      console.warn("Could not load Live tuning preference", error);
      return { ...DrillAdjustments.DEFAULT_TUNING };
    }
  }

  function loadDeveloperSettings() {
    try {
      const raw = localStorage.getItem(DEVELOPER_SETTINGS_STORAGE_KEY);
      const settings=DeveloperShotAnalysis?.sanitizeSettings(raw ? JSON.parse(raw) : {});
      if(settings?.calibration?.method==='projected-model' && settings.calibration.coordinateVersion<3){
        if(raw)localStorage.setItem(DEVELOPER_SETTINGS_STORAGE_KEY+'-before-gravity-v3',raw);
        settings.calibration=null; // Old poses used the former mirrored camera basis.
      }
      return settings;
    } catch (error) {
      console.warn("Could not load developer settings", error);
      return DeveloperShotAnalysis?.sanitizeSettings({}) || { enabled:false, retainLogs:false, retainVideo:false, retainImages:false, captureAudio:true, calibration:null };
    }
  }

  function saveDeveloperSettings() {
    developerSettings = DeveloperShotAnalysis.sanitizeSettings(developerSettings);
    try {
      localStorage.setItem(DEVELOPER_SETTINGS_STORAGE_KEY, JSON.stringify(developerSettings));
    } catch (error) {
      console.warn("Could not save developer settings", error);
    }
  }

  const DRILL_RECORDING_CONFIG_KEY = "ttrs-drill-recording-config-v1";
  const DRILL_RECORDING_LAST_KEY = "ttrs-drill-recording-last-v1";
  const DRILL_RECORDING_STREAMS = ["video", "audio", "shots", "imu", "photo"];
  const NATIVE_MOTION_SAMPLE_LAYOUT = [
    "sensorType", "sensorTimestampNs", "receivedElapsedRealtimeNs", "receivedEpochMs", "accuracy",
    "value0", "value1", "value2", "value3", "value4", "value5",
  ];
  const REQUIRED_IMU_SENSORS = ["android.sensor.accelerometer", "android.sensor.gyroscope"];
  const DRILL_RECORDING_PROFILES = {
    "720p240": { width:1280, height:720, fps:240, highSpeed:true },
    "4k30": { width:3840, height:2160, fps:30, highSpeed:false },
  };

  function readDrillRecordingStorage(key) {
    try { return JSON.parse(localStorage.getItem(key) || "null"); }
    catch (_) { return null; }
  }

  function drillRecordingOptions(saved = {}) {
    const profile = Object.hasOwn(DRILL_RECORDING_PROFILES, saved.profile) ? saved.profile : "720p240";
    return {
      profile,
      cameraId:typeof saved.cameraId === "string" ? saved.cameraId : "",
      streams:Object.fromEntries(DRILL_RECORDING_STREAMS.map(key => [key, saved.streams?.[key] === true])),
    };
  }

  const savedDrillRecording = readDrillRecordingStorage(DRILL_RECORDING_CONFIG_KEY) || {};
  let drillRecordingConfig = drillRecordingOptions(savedDrillRecording);
  let drillRecordingArmed = savedDrillRecording.armed === true &&
    Object.values(drillRecordingConfig.streams).some(Boolean);
  let drillRecordingRun = null;
  let lastDrillRecording = readDrillRecordingStorage(DRILL_RECORDING_LAST_KEY);
  let drillPreview = null;
  let drillRecordingFixture = "";
  let recordingStorageFixture = false;

  function renderRecordingStorage(settings) {
    const button = $("recordingStorageBtn");
    button.hidden = !recordingStorageFixture && typeof globalThis.NativeApp?.getDrillStorageSettings !== "function";
    if (button.hidden) return;
    settings ||= recordingStorageFixture ? { mode:"automatic", label:"SD card" } : nativeJson("getDrillStorageSettings");
    const label = settings?.error || (settings?.label ? `${settings.mode === "automatic" ? "Automatic · " : ""}${settings.label}` : "Storage unavailable");
    $("recordingStorageSummary").textContent = label;
    $("recordingStorageLocation").textContent = label;
    const locked = drillRecordingSettingsLocked();
    $("chooseRecordingFolderBtn").disabled = locked;
    $("useAutomaticRecordingStorageBtn").disabled = locked || settings?.mode === "automatic";
  }

  globalThis.__drillStorageChanged = payload => {
    const settings = JSON.parse(payload);
    if (settings.error) toast(settings.error);
    renderRecordingStorage(settings.error ? null : settings);
  };

  function drillRecordingSettingsLocked() {
    return Boolean(drillRecordingRun || drillPreview || playbackRunning || stopPromise || drillRecordingFixture === "locked");
  }

  function renderDrillRecording() {
    const panel = $("drillRecordingPanel");
    const supported = isNativeAndroidHost() && typeof globalThis.NativeApp?.appendDeveloperText === "function";
    panel.hidden = !supported && !drillRecordingFixture;
    if (panel.hidden) return;
    const locked = drillRecordingSettingsLocked();
    const count = Object.values(drillRecordingConfig.streams).filter(Boolean).length;
    const armed = drillRecordingArmed && count > 0;
    $("drillRecordingFields").disabled = locked;
    $("recordAllBtn").disabled = locked;
    $("recordSelectedBtn").hidden = armed || count === 0 || count === DRILL_RECORDING_STREAMS.length;
    $("recordSelectedBtn").disabled = locked;
    $("recordOffBtn").disabled = locked || !armed;
    for (const checkbox of panel.querySelectorAll("[data-drill-capture]")) {
      checkbox.checked = drillRecordingConfig.streams[checkbox.dataset.drillCapture];
    }
    $("drillRecordingProfile").value = drillRecordingConfig.profile;
    $("drillRecordingExportBtn").hidden = !lastDrillRecording?.stored;
    $("drillRecordingExportBtn").disabled = locked;
    const phase = drillRecordingRun?.status || (drillRecordingFixture === "locked" ? "recording" : null);
    $("drillRecordingStatus").textContent = phase === "preparing" ? "Preparing recording…"
      : phase === "recording" ? "Recording · settings locked"
      : phase === "finalizing" ? "Saving recording…"
      : locked && !drillPreview ? "Run in progress · settings locked"
      : armed ? "Recording on · applies to Play and Play one pass"
      : "Recording off · choose Record all or Record selected to turn it on";
  }

  function updateDrillRecordingConfig(changes, armed) {
    if (drillRecordingSettingsLocked()) return;
    drillRecordingConfig = drillRecordingOptions(changes);
    drillRecordingArmed = armed;
    localStorage.setItem(DRILL_RECORDING_CONFIG_KEY, JSON.stringify({
      ...drillRecordingConfig, armed:drillRecordingArmed,
    }));
    renderDrillRecording();
  }

  function drillCameraInUse() {
    const state = nativeJson("getNativeCameraState");
    return state?.cameraRequested || state?.cameraOpen || state?.recording || state?.pcmRecording
      || shotAnalysisCameraOn() || calibrationCaptureOperation?.status === "running"
      || cameraSweepOperation?.status === "running";
  }

  function configureDrillCamera(options, overrides = {}) {
    const { exposureTimeUs, iso, focusDistanceDiopters, aeCompensation } = overrides;
    const config = {
      ...DRILL_RECORDING_PROFILES[options.profile], enabled:true, allFrameResults:true,
      manual:exposureTimeUs != null && iso != null, exposureTimeUs, iso, focusDistanceDiopters,
      aeCompensation:aeCompensation ?? 0,
    };
    const result = nativeJson("configureNativeCameraSweep", JSON.stringify(config));
    if (!result?.ok) throw new Error(result?.error || "Could not configure the camera.");
    return config;
  }

  function clearDrillCameraProfile() {
    const result = nativeJson("configureNativeCameraSweep", JSON.stringify({ enabled:false }));
    if (!result?.ok) throw new Error(result?.error || "Could not reset the camera profile.");
  }

  async function openDrillCameraPreview() {
    if (drillRecordingSettingsLocked()) return;
    if (drillCameraInUse()) { toast("Close the other camera session first."); return; }
    const preview = drillPreview = { frame:null, promise:null, ownsCamera:false };
    const dialog = $("drillCameraPreviewDialog");
    const status = $("drillCameraPreviewStatus");
    status.textContent = "Opening camera…";
    dialog.showModal();
    renderDrillRecording();
    let previousViewport = "";
    const sync = () => {
      if (drillPreview !== preview || !dialog.open) return;
      const rect = $("drillCameraPreviewStage").getBoundingClientRect();
      const viewport = [rect.left / innerWidth, rect.top / innerHeight, rect.width / innerWidth, rect.height / innerHeight];
      const signature = viewport.join(",");
      if (signature !== previousViewport) {
        globalThis.NativeApp.setNativeCameraViewport(...viewport);
        previousViewport = signature;
      }
      preview.frame = requestAnimationFrame(sync);
    };
    sync();
    preview.promise = (async () => {
      try {
        configureDrillCamera(drillRecordingConfig);
        preview.ownsCamera = true;
        const started = await nativeCameraCommand("startNativeCamera", "camera-started", drillRecordingConfig.cameraId, false);
        status.textContent = `Live · ${started.width} × ${started.height}`;
      } catch (error) {
        globalThis.NativeApp?.setNativeCameraViewport?.(0, 0, 0, 0);
        cancelAnimationFrame(preview.frame);
        status.textContent = error.message;
      }
    })();
  }

  async function closeDrillCameraPreview() {
    const preview = drillPreview;
    if (!preview || preview.closing) return;
    preview.closing = true;
    cancelAnimationFrame(preview.frame);
    globalThis.NativeApp?.setNativeCameraViewport?.(0, 0, 0, 0);
    try {
      // Stop a pending open as well as a running preview.
      if (preview.ownsCamera) {
        await nativeCameraCommand("stopNativeCamera", ["camera-stopped", "camera-suspended"]);
        clearDrillCameraProfile();
      }
    } catch (error) { toast(error.message); }
    finally {
      drillPreview = null;
      renderDrillRecording();
    }
  }

  function drillRecordingFile(run, filename, value, append = false) {
    const sourceName = `${run.id}-${filename}`;
    const result = nativeJson(append ? "appendDeveloperText" : "storeDeveloperText", sourceName, value);
    if (!result?.sourceName) throw new Error(result?.error || `Could not write ${filename}.`);
    if (filename !== "manifest.json") addDrillRecordingMedia(run, filename, result.sourceName);
  }

  function addDrillRecordingMedia(run, archiveName, sourceName) {
    if (sourceName && !run.manifest.files.some(file => file.sourceName === sourceName)) {
      run.manifest.files.push({ sourceName, archiveName });
    }
  }

  function startDrillImu(run) {
    if (nativeMotionCaptureActive) throw new Error("Another motion sensor capture is active.");
    const catalog = nativeJson("getSensorCatalog");
    const requiredSensors = REQUIRED_IMU_SENSORS.map(type => catalog?.sensors?.find(sensor => sensor.stringType === type));
    if (requiredSensors.some(sensor => !sensor)) throw new Error("The phone’s accelerometer or gyroscope is unavailable.");
    const start = nativeJson("startMotionCapture", run.id);
    if (!start || start.error || start.sessionId !== run.id) throw new Error(start?.error || "Could not start IMU recording.");
    nativeMotionCaptureActive = run.imuStarted = true;
    run.manifest.imu = {
      schema:"android-sensor-samples/v1",
      sampleLayout:NATIVE_MOTION_SAMPLE_LAYOUT,
      timestampTimebase:"android-elapsed-realtime",
      requiredSensorTypes:requiredSensors.map(sensor => sensor.type),
      catalog, start, sampleCount:0, sampleCountsBySensorType:{}, droppedSamples:0,
    };
  }

  function drainDrillImu(run, stop = false) {
    const batch = nativeJson(stop ? "stopMotionCapture" : "drainMotionSamples");
    if (stop) nativeMotionCaptureActive = run.imuStarted = false;
    if (!Array.isArray(batch?.samples) || batch.sessionId !== run.id || batch.stopped !== stop) {
      throw new Error(batch?.error || "IMU recording is unavailable.");
    }
    if (batch.samples.length || batch.droppedSamples || stop) {
      drillRecordingFile(run, "imu.jsonl", JSON.stringify(batch) + "\n", true);
    }
    const imu = run.manifest.imu;
    imu.sampleCount += batch.samples.length;
    imu.droppedSamples += batch.droppedSamples || 0;
    for (const [type] of batch.samples) {
      imu.sampleCountsBySensorType[type] = (imu.sampleCountsBySensorType[type] || 0) + 1;
    }
    if (stop) imu.stop = { epochMs:batch.epochMs, elapsedRealtimeNs:batch.elapsedRealtimeNs };
  }

  function drillImuHasRequiredSamples(imu) {
    return imu?.requiredSensorTypes.every(type => imu.sampleCountsBySensorType[type] > 0);
  }

  function drainDrillRecording(run) {
    if (run.imuStarted) drainDrillImu(run);
    if (run.videoStarted) {
      const batch = nativeJson("drainNativeFrameMetadata");
      if (!batch || batch.error) throw new Error(batch?.error || "Camera metadata is unavailable.");
      const { frames, analysisFrames, analysisLayout, droppedAnalysisFrames, ...metadata } = batch;
      if (frames?.length || metadata.droppedFrames) {
        drillRecordingFile(run, "camera-frames.jsonl", JSON.stringify({ ...metadata, frames }) + "\n", true);
        run.manifest.cameraFrameResults += frames?.length || 0;
        run.manifest.droppedCameraResults += metadata.droppedFrames || 0;
      }
    }
    if (run.events.length) {
      drillRecordingFile(run, "shot-events.jsonl", run.events.map(event => JSON.stringify(event)).join("\n") + "\n", true);
      run.events.length = 0;
    }
  }

  function drillRecordingEvent(type, detail) {
    const run = drillRecordingRun;
    if (!run?.manifest.requested.streams.shots || !/^(playback-|shot-|robot-)/.test(type)) return;
    run.events.push({
      type,
      monotonicMs:performance.now(),
      epochMs:Date.now(),
      detail:safeAnalysisValue(detail),
    });
    if (type === "robot-ball-event") run.manifest.servedBallEvents += 1;
  }

  function drillRecordingStatus() {
    const run = drillRecordingRun;
    if (!run) return { status:lastDrillRecording?.status || "idle", active:false, last:lastDrillRecording };
    return { id:run.id, status:run.status, active:true, error:run.manifest.error || null,
      servedBallEvents:run.manifest.servedBallEvents, cameraFrameResults:run.manifest.cameraFrameResults,
      imuSamples:run.manifest.imu?.sampleCount || 0 };
  }

  async function captureDrillCalibrationPhoto(run, requireActive) {
    const motion = nativeMotionCaptureActive ? null : nativeJson("startMotionCapture", run.id + "-calibration");
    if (motion?.sessionId) nativeMotionCaptureActive = true;
    try {
      await new Promise(resolve => setTimeout(resolve, 500));
      requireActive();
      const photo = await nativeCameraCommand("captureNativeCalibrationStill", "still-captured", run.id + "-calibration",
        JSON.stringify({ automatic:true, unrotated:true }));
      run.manifest.calibrationPhoto = photo;
      addDrillRecordingMedia(run, "calibration.jpg", photo.sourceName);
      if (!photo.sourceName || photo.source !== "camera2-full-resolution-jpeg" || !photo.imageTimestampNs
          || photo.imageTimestampNs !== photo.appliedSettings?.sensorTimestampNs) {
        throw new Error("Could not capture a high-resolution calibration JPEG with matched metadata.");
      }
    } finally {
      if (motion?.sessionId) {
        const batch = nativeJson("stopMotionCapture");
        nativeMotionCaptureActive = false;
        if (batch?.samples?.length) drillRecordingFile(run, "calibration-motion.json", JSON.stringify(batch));
      }
    }
  }

  async function prepareDrillRecording(drill, requested, options) {
    const id = `drill-run-${Date.now()}-${makeId("capture")}`;
    const manifest = {
      schema:"table-tennis-robot-studio/drill-run/v1", id, requested, status:"preparing",
      startedAt:new Date().toISOString(), buildId:globalThis.__TTRS_BUILD_ID || null,
      drill:safeAnalysisValue(drill), finiteSets:options.finiteSets || null,
      calibration:safeAnalysisValue(calibrationAtPose(currentRobotPose())),
      cameraCalibration:safeAnalysisValue(developerSettings.calibration),
      tuning:safeAnalysisValue(liveTuning), robotBefore:safeAnalysisValue(robot.snapshot()),
      clockStart:{ ...nativeJson("getNativeRecordingClock"), performanceMs:performance.now(), performanceTimeOriginMs:performance.timeOrigin },
      files:[], cameraFrameResults:0, droppedCameraResults:0, servedBallEvents:0,
    };
    if (options.captureOnly) manifest.captureOnly = true;
    const run = drillRecordingRun = { id, manifest, status:"preparing", events:[], timer:null, stopRequested:false };
    updatePlayButton();
    els.runStatus.textContent = "Preparing drill recording…";
    const requireActive = () => {
      if (run.stopRequested) throw new Error("Recording setup canceled.");
    };
    try {
      if (els.shotAnalysisDialog.open || shotDatasetCaptureRunning || shotSingleCaptureRunning || drillPreview) {
        throw new Error("Close the other capture session first.");
      }
      if ((requested.streams.video || requested.streams.photo || requested.streams.audio) && drillCameraInUse()) {
        throw new Error("The native camera or microphone is already in use.");
      }
      globalThis.NativeApp?.setDrillRecordingKeepAwake?.(true);
      run.keepAwake = true;
      const storage = nativeJson("beginDrillRecordingStorage", id);
      if (!storage || storage.error) throw new Error(storage?.error || "Recording storage is unavailable.");
      run.storageStarted = true;
      manifest.storage = storage;
      if (!(storage?.availableBytes > (requested.streams.video ? 100 : 10) * 1024 * 1024)) {
        throw new Error("There is insufficient app storage to start recording.");
      }
      drillRecordingFile(run, "manifest.json", JSON.stringify(manifest, null, 2));

      if (requested.streams.video || requested.streams.photo) {
        globalThis.NativeApp.setNativeCameraViewport(0, 0, 0, 0);
        const profile = requested.streams.video ? configureDrillCamera(requested, options.cameraSettings || {}) : null;
        manifest.cameraRequested = profile;
        run.ownsCamera = true;
        manifest.cameraStarted = await nativeCameraCommand("startNativeCamera", "camera-started", requested.cameraId, requested.streams.audio && requested.streams.video);
        requireActive();
        manifest.camera = (nativeJson("getCameraMetadata")?.cameras || []).find(camera => camera.cameraId === manifest.cameraStarted.cameraId) || null;
        if (requested.streams.photo) {
          await captureDrillCalibrationPhoto(run, requireActive);
          requireActive();
        }
        if (requested.streams.video) {
          if (requested.streams.audio && !manifest.cameraStarted.audioEnabled) throw new Error("Microphone permission is required for audio capture.");
          const video = await nativeCameraCommand("startNativeRecording", "recording-started", id);
          run.videoStarted = true;
          manifest.videoStarted = video;
          if (video.width !== profile.width || video.height !== profile.height || video.frameRate !== profile.fps
              || Boolean(video.highSpeed) !== profile.highSpeed) throw new Error("The selected video resolution or frame rate is unavailable.");
          if (requested.streams.audio && !video.audioEnabled) throw new Error("The microphone could not start.");
        } else {
          await nativeCameraCommand("stopNativeCamera", "camera-stopped");
          run.ownsCamera = false;
        }
      }
      requireActive();
      if (requested.streams.audio && !requested.streams.video) {
        await nativeCameraCommand("startNativeStandaloneAudio", "standalone-audio-started", id);
        run.standaloneAudio = true;
      }
      requireActive();
      if (requested.streams.imu) startDrillImu(run);

      // Recorder.start acknowledges its request before the first sensor/sample delivery.
      const firstDataDeadline = performance.now() + 4000;
      do {
        requireActive();
        drainDrillRecording(run);
        const audio = requested.streams.audio ? nativeJson("getNativeCameraState")?.pcmHealth : null;
        if (audio?.error) throw new Error(audio.error);
        if ((!requested.streams.video || manifest.cameraFrameResults > 0)
          && (!requested.streams.audio || audio?.sampleFrames > 0)
          && (!requested.streams.imu || drillImuHasRequiredSamples(manifest.imu))) break;
        if (performance.now() >= firstDataDeadline) throw new Error("A selected recording stream is delivering no data.");
        await new Promise(resolve => setTimeout(resolve, 100));
      } while (true);
      run.timer = setInterval(() => {
        try {
          drainDrillRecording(run);
          const state = nativeJson("getNativeCameraState");
          if (requested.streams.audio && (!state?.pcmHealth?.running || state.pcmHealth.error)) {
            throw new Error(state?.pcmHealth?.error || "Microphone recording stopped.");
          }
          if (requested.streams.video && !state?.recording) throw new Error("Video recording stopped.");
          const availableBytes = nativeJson("getDrillRecordingAvailableBytes", id);
          if (!(availableBytes > (requested.streams.video ? 64 : 8) * 1024 * 1024)) {
            throw new Error("Recording stopped because storage is low or unavailable.");
          }
        } catch (error) {
          clearInterval(run.timer);
          manifest.error = error.message;
          run.endReason ||= "capture-error";
          els.runStatus.textContent = "Recording interrupted · stopping drill";
          if (manifest.captureOnly) void finishDrillRecording(run, run.endReason);
          else void stopPlayback();
        }
      }, 1000);
      run.status = manifest.status = "recording";
      return run;
    } catch (error) {
      manifest.error ||= error.message;
      await finishDrillRecording(run, run.endReason || (run.stopRequested ? "canceled" : "setup-error"));
      throw error;
    }
  }

  function finishDrillRecording(run, reason) {
    if (run.finalizing) return run.finalizing;
    run.status = "finalizing";
    updatePlayButton();
    run.finalizing = (async () => {
      const manifest = run.manifest;
      const errors = [];
      clearInterval(run.timer);
      clearTimeout(run.captureOnlyTimer);
      const attempt = async action => {
        try { return await action(); }
        catch (error) { errors.push(error.message); return null; }
      };

      if (run.imuStarted) await attempt(() => drainDrillImu(run, true));
      if (manifest.requested.streams.imu && (!drillImuHasRequiredSamples(manifest.imu) || manifest.imu.droppedSamples)) {
        errors.push("IMU recording is incomplete.");
      }

      let finalized = run.interruption;
      if (run.videoStarted && !finalized) {
        finalized = await attempt(() => nativeCameraCommand("stopNativeRecording", "recording-stopped"));
      } else if (run.standaloneAudio && !finalized) {
        finalized = await attempt(() => nativeCameraCommand("stopNativeStandaloneAudio", "standalone-audio-stopped"));
      }
      if (run.ownsCamera) {
        await attempt(() => nativeCameraCommand("stopNativeCamera", ["camera-stopped", "camera-suspended"]));
        await attempt(clearDrillCameraProfile);
      }
      finalized ||= run.interruption;
      await attempt(() => drainDrillRecording(run));
      manifest.videoStopped = run.videoStarted ? finalized || null : null;
      manifest.audio = finalized?.pcmAudio || null;
      if (manifest.requested.streams.audio && (!manifest.audio?.wavSourceName || manifest.audio.error || manifest.audio.metadataWriteError)) {
        errors.push(manifest.audio?.error || manifest.audio?.metadataWriteError || "Microphone recording is incomplete.");
      }
      addDrillRecordingMedia(run, "audio.wav", manifest.audio?.wavBytes > 44 ? manifest.audio.wavSourceName : null);
      addDrillRecordingMedia(run, "audio.json", manifest.audio?.metadataSourceName);
      if (finalized?.sourceName && finalized?.bytes > 0) {
        addDrillRecordingMedia(run, "video.mp4", finalized.sourceName);
        manifest.videoTimestamps = await attempt(() => nativeCameraCommand("indexNativeVideoTimestamps", "video-timestamps-indexed",
          finalized.sourceName, run.id + "-video-timestamps.csv", run.id + "-camera-frames.jsonl", run.id + "-frame-alignment.csv"));
        addDrillRecordingMedia(run, "video-timestamps.csv", manifest.videoTimestamps?.sourceName);
        addDrillRecordingMedia(run, "frame-alignment.csv", manifest.videoTimestamps?.alignmentSourceName);
        const matched = manifest.videoTimestamps?.matchedSamples || 0;
        const encoded = manifest.videoTimestamps?.sampleCount ?? null;
        manifest.videoFrameCoverage = {
          encodedSamples:encoded,
          cameraResults:manifest.cameraFrameResults,
          droppedCameraResults:manifest.droppedCameraResults,
          matchedSamples:matched,
          unmatchedEncodedSamples:encoded === null ? null : encoded - matched,
          alignment:matched ? "Ordinal from first sample, checked against consecutive timestamp intervals" : "No verified relative alignment",
        };
        if (!encoded || matched !== encoded) errors.push("Some encoded video frames could not be matched to Camera2 metadata.");
      } else if (run.videoStarted) errors.push(finalized?.recordingError || "Video recording is incomplete.");

      manifest.reason = reason;
      manifest.finishedAt = new Date().toISOString();
      manifest.clockEnd = { ...nativeJson("getNativeRecordingClock"), performanceMs:performance.now() };
      manifest.robotAfter = safeAnalysisValue(robot?.snapshot());
      manifest.errors = errors;
      manifest.status = ["completed", "stopped"].includes(reason) && !errors.length && !manifest.error ? "complete" : "partial";
      const filename = run.id + "-manifest.json";
      let stored = nativeJson("storeDeveloperText", filename, JSON.stringify(manifest, null, 2));
      let archive = null;
      if (stored?.sourceName && manifest.storage?.mode === "folder") {
        try {
          archive = await nativeCameraCommand("archiveDrillRecording", "drill-recording-archived", run.id,
            JSON.stringify(manifest, null, 2), JSON.stringify(manifest.files));
        } catch (error) {
          errors.push(`Could not save to the selected folder. The local recording was retained. ${error.message}`);
          manifest.status = "partial";
          stored = nativeJson("storeDeveloperText", filename, JSON.stringify(manifest, null, 2)) || stored;
        }
      }
      if (run.storageStarted) globalThis.NativeApp.finishDrillRecordingStorage(run.id);
      const result = { id:run.id, status:stored?.sourceName ? manifest.status : "error", stored:stored?.sourceName || null,
        error:manifest.error || errors[0] || stored?.error || null, archiveName:archive?.archiveName || null, manifest };
      lastDrillRecording = result;
      try { localStorage.setItem(DRILL_RECORDING_LAST_KEY, JSON.stringify(result)); }
      catch (_) {}
      if (run.keepAwake) globalThis.NativeApp?.setDrillRecordingKeepAwake?.(false);
      drillRecordingRun = null;
      updatePlayButton();
      if (reason !== "setup-error" && reason !== "canceled") {
        toast(result.status === "complete" ? "Drill recording saved." : result.error || "Drill recording incomplete.");
      }
      return result;
    })();
    return run.finalizing;
  }

  async function automationStartDrillRecording(options = {}) {
    if (!isNativeAndroidHost() || typeof globalThis.NativeApp?.appendDeveloperText !== "function") throw new Error("Drill recording requires the Android app.");
    if (drillRecordingSettingsLocked()) throw new Error("A drill or recording is already active.");
    const requested = drillRecordingOptions({ ...drillRecordingConfig, ...options,
      streams:options.streams ?? Object.fromEntries(DRILL_RECORDING_STREAMS.map(key => [key, true])) });
    if (!Object.values(requested.streams).some(Boolean)) throw new Error("Select at least one recording stream.");
    if (options.captureOnly) {
      if (!requested.streams.audio && !requested.streams.video && !requested.streams.photo && !requested.streams.imu) {
        throw new Error("Select a microphone, camera, or IMU stream for a capture test.");
      }
      const pending = prepareDrillRecording(activeDrill(), requested, options);
      void pending.then(run => {
        if (run.stopRequested) return finishDrillRecording(run, run.endReason || "canceled");
        const durationMs = Math.round(clamp(finite(options.durationMs, 3000), 500, 60000));
        run.captureOnlyTimer = setTimeout(() => { void finishDrillRecording(run, "completed"); }, durationMs);
      }).catch(error => console.error("Drill capture test failed", error));
      return drillRecordingStatus();
    }
    await automationConnectRobot();
    if (drillRecordingSettingsLocked()) throw new Error("A drill or recording is already active.");
    if (options.drillId && !setActiveDrill(options.drillSource, options.drillId)) throw new Error("The requested drill was not found.");
    const pending = startPlayback({ automation:true, purpose:"drill-recording", drillRecording:requested,
      cameraSettings:options.cameraSettings, finiteSets:options.finiteSets });
    if (!drillRecordingRun) {
      await pending;
      throw new Error(els.runStatus.textContent || "The selected drill could not start.");
    }
    void pending.catch(error => console.error("Drill recording failed", error));
    return drillRecordingStatus();
  }

  async function automationStopDrillRecording() {
    const run = drillRecordingRun;
    if (!run) return drillRecordingStatus();
    if (run.manifest.captureOnly) {
      run.stopRequested = true;
      if (run.status === "recording") await finishDrillRecording(run, run.endReason || "stopped");
    } else await stopPlayback();
    while (drillRecordingRun === run) await new Promise(resolve => setTimeout(resolve, 100));
    return drillRecordingStatus();
  }

  function safeAnalysisValue(value) {
    try {
      return JSON.parse(JSON.stringify(value, (_key, item) => {
        if (item instanceof Date) return item.toISOString();
        if (ArrayBuffer.isView(item)) return Array.from(item).slice(0, 128);
        return item;
      }));
    } catch (_) {
      return String(value);
    }
  }

  function nativeJson(method, ...args) {
    if (!isNativeAndroidHost() || typeof globalThis.NativeApp?.[method] !== "function") return null;
    try {
      const value = globalThis.NativeApp[method](...args);
      return typeof value === "string" ? JSON.parse(value) : safeAnalysisValue(value);
    } catch (error) {
      console.warn(`Native metadata call ${method} failed`, error);
      return { error:String(error?.message || error) };
    }
  }

  function nativeCameraCommand(method, types, ...args) {
    if (typeof globalThis.NativeApp?.[method] !== "function") return Promise.reject(new Error("Native Camera2 bridge is unavailable."));
    const requestId = `camera-${Date.now()}-${++nativeCameraRequestCounter}`;
    if (method === "captureNativeCalibrationStill") activeNativeCalibrationRequestId = requestId;
    return new Promise((resolve, reject) => {
      const timeoutMs = method === "archiveDrillRecording" ? 3600000
        : ["startNativeCamera","prepareNativeCalibrationFeatures","indexNativeVideoTimestamps"].includes(method) ? 120000 : 20000;
      const timer = setTimeout(() => {
        nativeCameraRequests.delete(requestId);
        try {
          if (method === "startNativeRecording") globalThis.NativeApp?.stopNativeRecording?.(`camera-timeout-cleanup-${Date.now()}`);
          if (method === "startNativeCamera") globalThis.NativeApp?.stopNativeCamera?.(`camera-timeout-cleanup-${Date.now()}`);
        } catch (_) {}
        reject(new Error(`${method} timed out.`));
      }, timeoutMs);
      nativeCameraRequests.set(requestId, {
        types:Array.isArray(types) ? types : [types],
        resolve:value => { clearTimeout(timer); resolve(value); },
        reject:error => { clearTimeout(timer); reject(error); },
      });
      try { globalThis.NativeApp[method](requestId, ...args); }
      catch (error) { clearTimeout(timer); nativeCameraRequests.delete(requestId); reject(error); }
    });
  }

  function shotAnalysisCameraOn() {
    return shotAnalysisNativeCameraActive || Boolean(shotAnalysisStream);
  }

  function shotAnalysisRecordingActive() {
    return shotAnalysisNativeRecording || shotAnalysisRecorder?.state === "recording";
  }

  function shotAnalysisRecordingBusy() {
    return shotAnalysisRecordingActive() || Boolean(shotAnalysisRecordingTransitionPromise);
  }

  function shotAnalysisVideoAvailable() {
    return Boolean(shotAnalysisVideoBlob?.size || (shotAnalysisNativeVideoName && shotAnalysisNativeVideoBytes > 0));
  }

  function discardUnretainedNativeMedia() {
    if (typeof globalThis.NativeApp?.deleteNativeCaptureMedia !== "function") return;
    if (!developerSettings.retainVideo) {
      const names = new Set([shotAnalysisNativeVideoName]);
      (shotAnalysisSession?.clips || []).forEach(clip => {
        names.add(clip?.video?.sourceName);
        names.add(clip?.audio?.wavSourceName);
        names.add(clip?.audio?.metadataSourceName);
      });
      names.forEach(name => {
        if (!name) return;
        try { globalThis.NativeApp.deleteNativeCaptureMedia(name); } catch (_) {}
      });
    }
    if (!developerSettings.retainImages) {
      shotAnalysisImages.forEach(image => {
        if (!image.nativeMediaName) return;
        try { globalThis.NativeApp.deleteNativeCaptureMedia(image.nativeMediaName); } catch (_) {}
      });
    }
  }

  function setNativeCameraUiActive(active) {
    els.shotAnalysisDialog?.classList.toggle("native-camera-active", active);
    if (!active) {
      stopNativeCameraViewportSync();
      if (nativeCameraOverlayFrameId != null) cancelAnimationFrame(nativeCameraOverlayFrameId);
      nativeCameraOverlayFrameId = null;
      try { globalThis.NativeApp?.setNativeCameraOverlay?.(""); } catch (_) {}
    }
  }

  function syncNativeCameraOverlay() {
    if (!shotAnalysisNativeCameraActive || typeof globalThis.NativeApp?.setNativeCameraOverlay !== "function") return;
    if (nativeCameraOverlayFrameId != null) cancelAnimationFrame(nativeCameraOverlayFrameId);
    nativeCameraOverlayFrameId = requestAnimationFrame(() => {
      nativeCameraOverlayFrameId = null;
      try { globalThis.NativeApp.setNativeCameraOverlay(els.shotAnalysisOverlay?.toDataURL("image/png") || ""); }
      catch (error) { console.warn("Could not mirror the camera guide to Android", error); }
    });
  }

  function updateNativeCameraViewport() {
    if (!shotAnalysisNativeCameraActive || typeof globalThis.NativeApp?.setNativeCameraViewport !== "function") return;
    const stage = els.shotAnalysisOverlay?.parentElement;
    if (!stage || innerWidth <= 0 || innerHeight <= 0) return;
    const rect = stage.getBoundingClientRect();
    const signature = [rect.left, rect.top, rect.width, rect.height, innerWidth, innerHeight]
      .map(value => Number(value).toFixed(1)).join(":");
    if (signature === nativeCameraViewportSignature) return;
    nativeCameraViewportSignature = signature;
    globalThis.NativeApp.setNativeCameraViewport(rect.left / innerWidth, rect.top / innerHeight, rect.width / innerWidth, rect.height / innerHeight);
  }

  function startNativeCameraViewportSync() {
    stopNativeCameraViewportSync();
    nativeCameraViewportSignature = "";
    const sync = () => {
      if (!shotAnalysisNativeCameraActive) { nativeCameraViewportFrameId = null; return; }
      updateNativeCameraViewport();
      nativeCameraViewportFrameId = requestAnimationFrame(sync);
    };
    nativeCameraViewportFrameId = requestAnimationFrame(sync);
  }

  function stopNativeCameraViewportSync() {
    if (nativeCameraViewportFrameId != null) cancelAnimationFrame(nativeCameraViewportFrameId);
    nativeCameraViewportFrameId = null;
    nativeCameraViewportSignature = "";
  }

  function appendNativeFrameMetadata(batch) {
    if (!shotAnalysisSession || !batch) return;
    const target = shotAnalysisSession.nativeFrameMetadata ||= { schema:"android-camera2-capture-results/v1", layout:batch.layout || [], batches:[], droppedFrames:0 };
    if (Array.isArray(batch.layout) && batch.layout.length) target.layout = batch.layout;
    if (Array.isArray(batch.frames) && batch.frames.length) target.batches.push({ drainedAtEpochMs:Date.now(), frames:batch.frames });
    target.droppedFrames += finite(batch.droppedFrames, 0);
    target.analysisLayout ||= [];
    target.analysisBatches ||= [];
    target.droppedAnalysisFrames = finite(target.droppedAnalysisFrames, 0) + finite(batch.droppedAnalysisFrames, 0);
    if (Array.isArray(batch.analysisLayout) && batch.analysisLayout.length) target.analysisLayout = batch.analysisLayout;
    if (Array.isArray(batch.analysisFrames) && batch.analysisFrames.length) target.analysisBatches.push({ drainedAtEpochMs:Date.now(), frames:batch.analysisFrames });
  }

  function appendNativeMotionBatch(batch) {
    if (!shotAnalysisSession || !batch) return;
    const motion = shotAnalysisSession.motion ||= { schema:"android-sensor-samples/v1", sampleLayout:NATIVE_MOTION_SAMPLE_LAYOUT, batches:[], droppedSamples:0 };
    if (Array.isArray(batch.samples) && batch.samples.length) {
      motion.batches.push({
        drainedAtEpochMs:batch.epochMs,
        drainedAtElapsedRealtimeNs:batch.elapsedRealtimeNs,
        samples:batch.samples,
      });
    }
    motion.droppedSamples += finite(batch.droppedSamples, 0);
    if (batch.stopped) motion.stoppedAt = { epochMs:batch.epochMs, elapsedRealtimeNs:batch.elapsedRealtimeNs };
  }

  function sampleCameraControls() {
    if (!shotAnalysisSession || !shotAnalysisStream) return;
    const track = shotAnalysisStream.getVideoTracks?.()[0];
    if (!track) return;
    shotAnalysisSession.cameraControlSamples ||= [];
    shotAnalysisSession.cameraControlSamples.push({
      monotonicMs:Number((performance.now() - shotAnalysisSession.performanceOriginMs).toFixed(3)),
      epochMs:Date.now(),
      settings:safeAnalysisValue(track.getSettings?.() || {}),
    });
  }

  function startNativeMotionCapture() {
    if (!shotAnalysisSession || nativeMotionCaptureActive) return;
    const start = nativeJson("startMotionCapture", shotAnalysisSession.id);
    if (!start) return;
    nativeMotionCaptureActive = !start.error;
    shotAnalysisSession.motion ||= { schema:"android-sensor-samples/v1", sampleLayout:NATIVE_MOTION_SAMPLE_LAYOUT, batches:[], droppedSamples:0 };
    shotAnalysisSession.motion.start = start;
    if (nativeMotionDrainTimer) clearInterval(nativeMotionDrainTimer);
    sampleCameraControls();
    nativeMotionDrainTimer = setInterval(() => {
      appendNativeMotionBatch(nativeJson("drainMotionSamples"));
      appendNativeFrameMetadata(nativeJson("drainNativeFrameMetadata"));
      sampleCameraControls();
    }, 1000);
  }

  function stopNativeMotionCapture() {
    if (nativeMotionDrainTimer) clearInterval(nativeMotionDrainTimer);
    nativeMotionDrainTimer = null;
    if (!nativeMotionCaptureActive || drillRecordingRun?.imuStarted) return;
    appendNativeMotionBatch(nativeJson("stopMotionCapture"));
    appendNativeFrameMetadata(nativeJson("drainNativeFrameMetadata"));
    sampleCameraControls();
    nativeMotionCaptureActive = false;
  }

  function cameraSettingsForAnalysis() {
    if (shotAnalysisNativeCameraActive) return {
      width:shotAnalysisNativeVideoSize.width,
      height:shotAnalysisNativeVideoSize.height,
      frameRate:shotAnalysisNativeFrameRate,
      aspectRatio:shotAnalysisNativeVideoSize.width / Math.max(1, shotAnalysisNativeVideoSize.height),
      facingMode:"environment",
      resizeMode:"crop-and-scale",
      cameraId:shotAnalysisNativeCameraId,
      horizontalFovDeg:DeveloperShotAnalysis.cameraHorizontalFovDeg(shotAnalysisNativeCameraInfo, 78),
      focalLengthsMm:safeAnalysisValue(shotAnalysisNativeCameraInfo?.focalLengthsMm || []),
      physicalSizeMm:safeAnalysisValue(shotAnalysisNativeCameraInfo?.physicalSizeMm || null),
      configurationSignature:String(shotAnalysisNativeAppliedSettings?.configurationSignature || ""),
      appliedSettings:safeAnalysisValue(shotAnalysisNativeAppliedSettings),
      transport:"android-camera2",
    };
    const raw = shotAnalysisStream?.getVideoTracks?.()[0]?.getSettings?.() || {};
    return {
      width: finite(raw.width, 0),
      height: finite(raw.height, 0),
      frameRate: finite(raw.frameRate, 0),
      aspectRatio: finite(raw.aspectRatio, 0),
      facingMode: raw.facingMode ? String(raw.facingMode) : "",
      resizeMode: raw.resizeMode ? String(raw.resizeMode) : "",
    };
  }

  function cameraTrackDetailsForAnalysis() {
    if (shotAnalysisNativeCameraActive) return { video:{ label:`Camera2 ${shotAnalysisNativeCameraId}`, settings:cameraSettingsForAnalysis(), constraints:{}, capabilities:{} }, audio:shotAnalysisNativeAudioEnabled ? { label:"Android microphone", settings:{ sampleRate:48000 }, constraints:{}, capabilities:{} } : null };
    const videoTrack = shotAnalysisStream?.getVideoTracks?.()[0];
    const audioTrack = shotAnalysisStream?.getAudioTracks?.()[0];
    const describe = track => track ? {
      label:String(track.label || ""),
      settings:safeAnalysisValue(track.getSettings?.() || {}),
      constraints:safeAnalysisValue(track.getConstraints?.() || {}),
      capabilities:safeAnalysisValue(track.getCapabilities?.() || {}),
    } : null;
    return { video:describe(videoTrack), audio:describe(audioTrack) };
  }

  function newShotAnalysisSession() {
    const drill = activeDrill();
    const createdAt = new Date().toISOString();
    shotAnalysisSession = {
      id: `shot-analysis-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`,
      format: "table-tennis-robot-studio/developer-shot-analysis",
      formatVersion: 3,
      createdAt,
      performanceTimeOrigin: performance.timeOrigin,
      performanceOriginMs: performance.now(),
      buildId: String(globalThis.__TTRS_BUILD_ID || "development"),
      userAgent: navigator.userAgent,
      viewport: { width: innerWidth, height: innerHeight, devicePixelRatio: finite(devicePixelRatio, 1) },
      drill: drill ? { id: drill.id, name: isActiveBuiltIn() ? builtInDisplayName(drill.name) : drill.name, source: library.activeDrillSource } : null,
      drillDefinition: drill ? safeAnalysisValue(drill) : null,
      hardware: {
        robot:safeAnalysisValue(robot?.snapshot?.() || null),
        protocol:{ sequenceRecordLimit:NOVA_SEQUENCE_RECORD_LIMIT, streamComboLimit:NOVA_STREAM_COMBO_LIMIT },
        platform:String(navigator.platform || ""),
        hardwareConcurrency:finite(navigator.hardwareConcurrency, 0),
        nativeApp:nativeJson("getInfo"),
      },
      model: {
        table: safeAnalysisValue(library?.calibration?.table),
        pose: safeAnalysisValue(currentRobotPose()),
        physics: safeAnalysisValue(library?.calibration?.physics),
        novaSpeedModel: safeAnalysisValue(library?.calibration?.nova?.speedModel),
      },
      camera: cameraSettingsForAnalysis(),
      cameraTracks: cameraTrackDetailsForAnalysis(),
      cameraControlSamples: [],
      androidCameraMetadata:nativeJson("getCameraMetadata"),
      androidSensorCatalog:nativeJson("getSensorCatalog"),
      cameraCalibration: safeAnalysisValue(developerSettings.calibration),
      timingSchema: {
        clockMapping:"performanceTimeOrigin + monotonicMs maps web performance timestamps to epoch time; Android sensor batches include simultaneous epoch and elapsedRealtime anchors.",
        frameLayout:["sessionMonotonicMs","mediaTimeSeconds","presentedFrames","width","height","captureTimeMsOrNull"],
        sensorTimestamp:"Android SensorEvent.timestamp nanoseconds on the elapsedRealtime time base.",
      },
      motion: { schema:"android-sensor-samples/v1", sampleLayout:["sensorType","sensorTimestampNs","receivedElapsedRealtimeNs","receivedEpochMs","accuracy","value0","value1","value2","value3","value4","value5"], batches:[], droppedSamples:0 },
      nativeFrameMetadata: { schema:"android-camera2-capture-results/v1", layout:[], batches:[], droppedFrames:0 },
      events: [],
      frames: [],
      imageCount: 0,
      video: null,
      clips: [],
    };
    shotAnalysisImages = [];
    shotAnalysisVideoBlob = null;
    shotAnalysisNativeVideoName = "";
    shotAnalysisNativeVideoBytes = 0;
    shotAnalysisNativeVideoMimeType = "video/mp4";
    shotAnalysisRecorderChunks = [];
    shotDatasetDelivered = 0;
    shotAnalysisExpectedShot = null;
    shotAnalysisActiveCaptureId = "";
    analysisLog("session-start", { createdAt });
    renderShotAnalysisControls();
    return shotAnalysisSession;
  }

  function ensureShotAnalysisSession() {
    return shotAnalysisSession || newShotAnalysisSession();
  }

  function analysisLog(type, detail = {}) {
    drillRecordingEvent(type, detail);
    if (!developerSettings?.enabled || !shotAnalysisSession) return;
    const event = {
      type: String(type),
      monotonicMs: Number((performance.now() - shotAnalysisSession.performanceOriginMs).toFixed(3)),
      epochMs: Date.now(),
      detail: safeAnalysisValue(detail),
    };
    shotAnalysisSession.events.push(event);
    if (shotAnalysisSession.events.length > 5000) shotAnalysisSession.events.splice(0, shotAnalysisSession.events.length - 5000);
    renderShotAnalysisSummary();
  }

  function shotAnalysisLogObject() {
    if (!shotAnalysisSession) return null;
    return {
      ...shotAnalysisSession,
      camera: cameraSettingsForAnalysis(),
      cameraTracks: cameraTrackDetailsForAnalysis(),
      hardware:{ ...shotAnalysisSession.hardware, robot:safeAnalysisValue(robot?.snapshot?.() || null) },
      cameraCalibration: safeAnalysisValue(developerSettings.calibration),
      media: {
        video:safeAnalysisValue(shotAnalysisSession.video),
        clips:safeAnalysisValue(shotAnalysisSession.clips || []),
        images:shotAnalysisImages.map(({ blob, ...metadata }) => safeAnalysisValue(metadata)),
      },
      retained: {
        logs: developerSettings.retainLogs,
        video: developerSettings.retainVideo,
        images: developerSettings.retainImages,
      },
    };
  }

  async function persistShotAnalysisSession(reason = "update") {
    if (!shotAnalysisSession) return;
    const retainsAnything = developerSettings.retainLogs || developerSettings.retainVideo || developerSettings.retainImages;
    if (!retainsAnything) return;
    const summary = {
      id: shotAnalysisSession.id,
      createdAt: shotAnalysisSession.createdAt,
      updatedAt: new Date().toISOString(),
      reason,
      drill: shotAnalysisSession.drill,
      eventCount: shotAnalysisSession.events.length,
      frameCount: shotAnalysisSession.frames.length,
      imageCount: shotAnalysisSession.imageCount,
      videoBytes: shotAnalysisVideoBlob?.size || shotAnalysisNativeVideoBytes || shotAnalysisSession.video?.bytes || 0,
    };
    try {
      await DeveloperShotAnalysis.putSession(summary);
      if (developerSettings.retainLogs) {
        const blob = new Blob([JSON.stringify(shotAnalysisLogObject(), null, 2)], { type: "application/json" });
        await DeveloperShotAnalysis.putArtifact({
          id: `${shotAnalysisSession.id}-log`, sessionId: shotAnalysisSession.id, kind: "log",
          createdAt: summary.updatedAt, mimeType: blob.type, bytes: blob.size, blob,
        });
      }
      void refreshDeveloperStorageStatus();
    } catch (error) {
      analysisLog("storage-error", { message: error.message });
      if (els.developerStorageStatus) els.developerStorageStatus.textContent = `Storage error: ${error.message}`;
    }
  }

  function formatBytes(bytes) {
    const value = Math.max(0, finite(bytes, 0));
    if (value < 1024) return `${Math.round(value)} B`;
    if (value < 1024 ** 2) return `${fmt(value / 1024, 1)} KB`;
    return `${fmt(value / 1024 ** 2, 1)} MB`;
  }

  async function refreshDeveloperStorageStatus() {
    if (!els.developerStorageStatus || !developerSettings.enabled) return;
    try {
      const sessions = await DeveloperShotAnalysis.listSessions();
      const estimate = await navigator.storage?.estimate?.();
      const usage = Number.isFinite(estimate?.usage) ? ` · ${formatBytes(estimate.usage)} browser storage used` : "";
      const nativeStorage = nativeJson("getNativeCaptureStorage");
      const nativeUsage = Number.isFinite(nativeStorage?.bytes)
        ? ` · ${nativeStorage.files || 0} native media file${nativeStorage.files === 1 ? "" : "s"} (${formatBytes(nativeStorage.bytes)})`
        : "";
      els.developerStorageStatus.textContent = `${sessions.length} retained capture session${sessions.length === 1 ? "" : "s"}${usage}${nativeUsage}`;
    } catch (error) {
      els.developerStorageStatus.textContent = `Persistent artifact storage unavailable: ${error.message}`;
    }
  }

  function renderDeveloperSettings() {
    if (!els.developerModeInput) return;
    els.developerModeInput.checked = developerSettings.enabled;
    els.developerRetentionOptions.hidden = !developerSettings.enabled;
    els.developerRetainLogsInput.checked = developerSettings.retainLogs;
    els.developerRetainVideoInput.checked = developerSettings.retainVideo;
    els.developerRetainImagesInput.checked = developerSettings.retainImages;
    els.developerCaptureAudioInput.checked = developerSettings.captureAudio;
    els.developerAnalyzeShotBtn.disabled = !developerSettings.enabled;
    els.developerDatasetBtn.disabled = !developerSettings.enabled;
    if (els.shotAnalysisCameraSide) els.shotAnalysisCameraSide.value = developerSettings.cameraSide;
    if (els.shotAnalysisShowProjectionInput) els.shotAnalysisShowProjectionInput.checked = developerSettings.showCalibrationProjection !== false;
    els.shotCameraDistanceInput.value = String(developerSettings.cameraDistanceCm);
    els.shotCameraDistanceOutput.textContent = `${developerSettings.cameraDistanceCm} cm`;
    els.shotCameraHeightInput.value = String(developerSettings.cameraHeightAboveNetCm);
    els.shotCameraHeightOutput.textContent = `${developerSettings.cameraHeightAboveNetCm} cm`;
    els.shotCameraPitchInput.value = String(developerSettings.cameraPitchDeg);
    els.shotCameraPitchOutput.textContent = `${developerSettings.cameraPitchDeg}°`;
    if (els.shotDatasetRepetitions && document.activeElement !== els.shotDatasetRepetitions) els.shotDatasetRepetitions.value = String(developerSettings.datasetRepetitions);
    if (els.shotDatasetInterval && document.activeElement !== els.shotDatasetInterval) els.shotDatasetInterval.value = String(developerSettings.datasetIntervalSeconds);
    if (els.androidAppDownloadCard) els.androidAppDownloadCard.hidden = isNativeAndroidHost();
    if (!developerSettings.enabled) els.developerStorageStatus.textContent = "";
    renderShotAnalysisControls();
  }

  function isNativeAndroidHost() {
    try {
      return globalThis.NativeApp?.isNativeHost?.() === true;
    } catch (_) {
      return false;
    }
  }

  function downloadAndroidApp() {
    const link = els.androidAppDownloadBtn;
    if (!link) return;
    const download = document.createElement("a");
    download.href = link.href;
    download.download = link.getAttribute("download") || "table-tennis-robot-studio-android-preview.apk";
    document.body.appendChild(download);
    download.click();
    download.remove();
  }

  function offerAndroidAppForCamera() {
    askConfirm(
      "Use the Android app for camera capture",
      "The browser version remains available for drills and robot control. Install the local Android app to use camera and audio dataset features with native camera access.",
      downloadAndroidApp,
      { actionLabel:"Download Android app", actionClass:"primary" },
    );
  }

  function shotAnalysisVideoContentRect() {
    const canvas = els.shotAnalysisOverlay;
    const width = Math.max(1, canvas?.clientWidth || 1);
    const height = Math.max(1, canvas?.clientHeight || 1);
    const videoWidth = shotAnalysisNativeCameraActive ? shotAnalysisNativeVideoSize.width : (els.shotAnalysisVideo?.videoWidth || 16);
    const videoHeight = shotAnalysisNativeCameraActive ? shotAnalysisNativeVideoSize.height : (els.shotAnalysisVideo?.videoHeight || 9);
    const videoAspect = videoWidth / videoHeight;
    const stageAspect = width / height;
    // The video uses object-fit: cover so the preview has no black bars. Keep
    // the crop in the overlay coordinate system: the image can extend beyond
    // the stage on its cropped axis, and normalized landmark/projection points
    // remain aligned with the visible pixels.
    if (stageAspect > videoAspect) {
      const contentHeight = width / videoAspect;
      return { x:0, y:(height - contentHeight) / 2, width, height:contentHeight };
    }
    const contentWidth = height * videoAspect;
    return { x:(width - contentWidth) / 2, y:0, width:contentWidth, height };
  }

  function shotAnalysisProjectedTable(content) {
    const table = library.calibration?.table || { length:2.74, width:1.525, netHeight:.1525 };
    const fitted = DeveloperShotAnalysis.calibrationMatchesCamera(developerSettings.calibration, shotAnalysisNativeCameraId, shotAnalysisNativeAppliedSettings?.configurationSignature)
      ? developerSettings.calibration?.pose : null;
    if (fitted) {
      const geometry = CameraExtrinsicCalibration.modelGeometry(fitted, {
        width:content.width,
        height:content.height,
        horizontalFovDeg:DeveloperShotAnalysis.cameraHorizontalFovDeg(shotAnalysisNativeCameraInfo, 78),
        ...(developerSettings.calibration?.cameraIntrinsics||{}),
      }, table, developerSettings.cameraSide);
      const offsetPoint = point => point ? { x:content.x+point.x, y:content.y+point.y } : null;
      const offsetLine = line => line?.map(offsetPoint);
      return {
        corners:geometry.corners.map(offsetPoint),
        netTop:offsetLine(geometry.netTop),
        netUpper:offsetLine(geometry.netUpper),
        netLower:offsetLine(geometry.netLower),
        netPosts:geometry.netPosts.map(offsetLine),
        centre:offsetLine(geometry.centre),
        innerEdges:geometry.innerEdges.map(feature => offsetLine(feature.edge)),
        camera:{
          distanceCm:Math.round(geometry.pose.distanceM*100),
          heightCm:Math.round((geometry.pose.heightAboveTableM-table.netHeight)*100),
          pitchDeg:Number(geometry.pose.downDeg.toFixed(1)),
        },
        fitted:true,
        netStringThicknessMm:geometry.pose.netStringThicknessM*1000,
      };
    }
    const distanceM = developerSettings.cameraDistanceCm / 100;
    const tableSurface = library.calibration.tableHeight;
    const cameraHeight = tableSurface + table.netHeight + developerSettings.cameraHeightAboveNetCm / 100;
    const side = developerSettings.cameraSide === "right" ? 1 : -1;
    const horizontalDistance = distanceM + table.width / 2;
    const downAngle = Math.atan2(cameraHeight - tableSurface, horizontalDistance)
      + developerSettings.cameraPitchDeg * Math.PI / 180;
    const cosDown = Math.cos(downAngle), sinDown = Math.sin(downAngle);
    const forward = { x:0, y:-side * cosDown, z:-sinDown };
    const right = { x:1, y:0, z:0 };
    // The image-up basis must point toward the tabletop's positive vertical
    // direction for either side of the table. The side sign is opposite the
    // forward lateral direction; using the same sign mirrors the basis and
    // projects the whole table below the camera frame.
    const up = { x:0, y:-side * sinDown, z:cosDown };
    const camera = { x:table.length / 2, y:side * (table.width / 2 + distanceM), z:cameraHeight };
    const fovX = DeveloperShotAnalysis.cameraHorizontalFovDeg(shotAnalysisNativeCameraInfo, 78) * Math.PI / 180;
    const fovY = 2 * Math.atan(Math.tan(fovX / 2) * content.height / content.width);
    const project = point => {
      const delta = { x:point.x-camera.x, y:point.y-camera.y, z:point.z-camera.z };
      const depth = delta.x*forward.x + delta.y*forward.y + delta.z*forward.z;
      if (depth <= .02) return null;
      const horizontal = delta.x*right.x + delta.y*right.y + delta.z*right.z;
      const vertical = delta.x*up.x + delta.y*up.y + delta.z*up.z;
      return {
        x:content.x + content.width * (.5 + horizontal / (depth * 2 * Math.tan(fovX/2))),
        y:content.y + content.height * (.5 - vertical / (depth * 2 * Math.tan(fovY/2))),
      };
    };
    const point = (x, y, z = tableSurface) => project({ x, y, z });
    return {
      corners:[point(0,side*table.width/2), point(0,-side*table.width/2), point(table.length,-side*table.width/2), point(table.length,side*table.width/2)],
      netTop:[point(table.length/2,-side*table.width/2,tableSurface + table.netHeight), point(table.length/2,side*table.width/2,tableSurface + table.netHeight)],
      netPosts:[
        [point(table.length/2,-side*table.width/2,tableSurface), point(table.length/2,-side*table.width/2,tableSurface + table.netHeight)],
        [point(table.length/2,side*table.width/2,tableSurface), point(table.length/2,side*table.width/2,tableSurface + table.netHeight)],
      ],
      centre:[point(0,0), point(table.length,0)],
      camera:{ distanceCm:developerSettings.cameraDistanceCm, heightCm:developerSettings.cameraHeightAboveNetCm, pitchDeg:developerSettings.cameraPitchDeg },
    };
  }

  function drawShotAnalysisOverlay() {
    const canvas = els.shotAnalysisOverlay;
    if (!canvas) return;
    const width = Math.max(1, canvas.clientWidth);
    const height = Math.max(1, canvas.clientHeight);
    const ratio = Math.max(1, finite(devicePixelRatio, 1));
    const pixelWidth = Math.round(width * ratio);
    const pixelHeight = Math.round(height * ratio);
    if (canvas.width !== pixelWidth || canvas.height !== pixelHeight) { canvas.width = pixelWidth; canvas.height = pixelHeight; }
    const context = canvas.getContext("2d");
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    const content = shotAnalysisVideoContentRect();
    if (document.body.dataset.visualFixture === "shot-calibration") {
      const background = context.createLinearGradient(0, content.y, 0, content.y + content.height);
      background.addColorStop(0, "#263341");
      background.addColorStop(.58, "#151d25");
      background.addColorStop(1, "#0c1117");
      context.fillStyle = background;
      context.fillRect(content.x, content.y, content.width, content.height);
      const fixtureProjection = shotAnalysisProjectedTable(content);
      if (fixtureProjection.corners.every(Boolean)) {
        context.fillStyle = "#174c4d";
        context.beginPath();
        fixtureProjection.corners.forEach((point, index) => index ? context.lineTo(point.x, point.y) : context.moveTo(point.x, point.y));
        context.closePath();
        context.fill();
      }
    }
    const savedCalibration = DeveloperShotAnalysis.calibrationMatchesCamera(developerSettings.calibration, shotAnalysisNativeCameraId, shotAnalysisNativeAppliedSettings?.configurationSignature)
      ? developerSettings.calibration : null;
    if (savedCalibration?.pose && developerSettings.showCalibrationProjection === false && !shotAnalysisMarking) {
      syncNativeCameraOverlay();
      return;
    }
    const points = shotAnalysisMarking ? shotAnalysisWorkingLandmarks : (savedCalibration?.landmarks || []);
    const screenPoints = points.map(point => ({ x:content.x + point.x * content.width, y:content.y + point.y * content.height }));
    context.lineWidth = 2;
    context.strokeStyle = "rgba(198,168,255,.95)";
    context.fillStyle = "rgba(30,20,48,.45)";
    if (!screenPoints.length || (savedCalibration?.pose && developerSettings.showCalibrationProjection !== false && !shotAnalysisMarking)) {
      const projected = shotAnalysisProjectedTable(content);
      const guide = projected.corners;
      if (guide.some(point => !point)) {
        context.setLineDash([8, 7]);
        context.strokeRect(content.x + content.width * .08, content.y + content.height * .12, content.width * .84, content.height * .76);
        context.setLineDash([]);
        syncNativeCameraOverlay();
        return;
      }
      // Regulation table markings: 20 mm perimeter lines and a 3 mm
      // longitudinal centre line. Scale the strokes from the projected table
      // width so they remain physically proportional at different distances.
      const projectedWidth = Math.hypot(guide[0].x-guide[1].x, guide[0].y-guide[1].y);
      const tableWidth = library.calibration?.table?.width || 1.525;
      context.lineWidth = Math.max(2, projectedWidth * .02 / tableWidth);
      context.setLineDash([]);
      context.beginPath();
      guide.forEach((point, index) => index ? context.lineTo(point.x, point.y) : context.moveTo(point.x, point.y));
      context.closePath();
      context.stroke();
      if (projected.innerEdges?.length) {
        context.strokeStyle = "rgba(255,255,255,.68)";
        context.lineWidth = 1;
        context.beginPath();
        projected.innerEdges.forEach(line => {
          if (!line?.[0] || !line?.[1]) return;
          context.moveTo(line[0].x,line[0].y);
          context.lineTo(line[1].x,line[1].y);
        });
        context.stroke();
      }
      context.setLineDash([]);
      context.strokeStyle = "rgba(88,214,178,.95)";
      context.lineWidth = Math.max(1, projectedWidth * .003 / tableWidth);
      context.beginPath();
      context.moveTo(projected.netTop[0].x, projected.netTop[0].y);
      context.lineTo(projected.netTop[1].x, projected.netTop[1].y);
      projected.netPosts.forEach(post => {
        context.moveTo(post[0].x, post[0].y);
        context.lineTo(post[1].x, post[1].y);
      });
      context.moveTo(projected.centre[0].x, projected.centre[0].y);
      context.lineTo(projected.centre[1].x, projected.centre[1].y);
      context.stroke();
      if (projected.netUpper?.[0] && projected.netLower?.[0]) {
        context.fillStyle = "rgba(255,255,255,.16)";
        context.strokeStyle = "rgba(255,255,255,.85)";
        context.lineWidth = 1;
        context.beginPath();
        context.moveTo(projected.netUpper[0].x,projected.netUpper[0].y);
        context.lineTo(projected.netUpper[1].x,projected.netUpper[1].y);
        context.lineTo(projected.netLower[1].x,projected.netLower[1].y);
        context.lineTo(projected.netLower[0].x,projected.netLower[0].y);
        context.closePath(); context.fill(); context.stroke();
      }
      context.font = `${width < 360 ? "700 9px" : "700 11px"} system-ui`;
      context.textAlign = "center";
      context.fillStyle = "rgba(229,215,250,.92)";
      context.fillText(projected.fitted ? "FITTED TABLE · EDGES + NET STRING" : "PROJECTED TABLE · NET + CENTRE LINE", width / 2, Math.max(16, content.y + 20));
      context.font = `${width < 360 ? "600 8px" : "600 10px"} system-ui`;
      context.fillText(`${projected.camera.distanceCm} cm side · net + ${projected.camera.heightCm} cm · ${projected.camera.pitchDeg}°${projected.fitted ? ` · ${fmt(projected.netStringThicknessMm,1)} mm string` : ""}`, width / 2, Math.max(31, content.y + 38));
      syncNativeCameraOverlay();
      return;
    }
    context.beginPath();
    screenPoints.slice(0, 4).forEach((point, index) => index ? context.lineTo(point.x, point.y) : context.moveTo(point.x, point.y));
    if (screenPoints.length >= 4) context.closePath();
    context.stroke();
    if (screenPoints.length >= 6) {
      context.strokeStyle = "rgba(88,214,178,.95)";
      context.lineWidth = 2;
      context.beginPath();
      context.moveTo(screenPoints[4].x, screenPoints[4].y);
      context.lineTo(screenPoints[5].x, screenPoints[5].y);
      // The two side posts are the midpoints of the table's corresponding
      // long edges. This keeps the calibrated net visibly attached to the
      // tabletop rather than floating above it.
      const postLeft = { x:(screenPoints[0].x + screenPoints[3].x) / 2, y:(screenPoints[0].y + screenPoints[3].y) / 2 };
      const postRight = { x:(screenPoints[1].x + screenPoints[2].x) / 2, y:(screenPoints[1].y + screenPoints[2].y) / 2 };
      context.moveTo(postLeft.x, postLeft.y);
      context.lineTo(screenPoints[4].x, screenPoints[4].y);
      context.moveTo(postRight.x, postRight.y);
      context.lineTo(screenPoints[5].x, screenPoints[5].y);
      context.stroke();
    }
    screenPoints.forEach((point, index) => {
      context.beginPath();
      context.fillStyle = index < 4 ? "#c6a8ff" : "#58d6b2";
      context.arc(point.x, point.y, 7, 0, Math.PI * 2);
      context.fill();
      context.fillStyle = "#10131a";
      context.font = "900 10px system-ui";
      context.textAlign = "center";
      context.fillText(String(index + 1), point.x, point.y + 3.5);
    });
    syncNativeCameraOverlay();
  }

  function shotAnalysisLandmarkText() {
    if (shotAnalysisMarking) {
      const index = shotAnalysisWorkingLandmarks.length;
      return index < DeveloperShotAnalysis.LANDMARK_LABELS.length
        ? `Tap ${index + 1} of 6: ${DeveloperShotAnalysis.LANDMARK_LABELS[index]}.`
        : "All six landmarks marked.";
    }
    const count = developerSettings.calibration?.landmarks?.length || 0;
    if (developerSettings.calibration?.method === "projected-model") {
      const quality=developerSettings.calibration.quality||{};
      return `Auto-calibrated ${quality.confidence||"unknown"} confidence · ${fmt(quality.score*100,0)}% fit · ${fmt(developerSettings.calibration.netStringThicknessMm,1)} mm net string.`;
    }
    return count >= 6
      ? `Six landmarks saved ${developerSettings.calibration.updatedAt ? `· ${new Date(developerSettings.calibration.updatedAt).toLocaleString()}` : ""}.`
      : count >= 4 ? "Four table corners saved; mark again to add the net-post tops." : "No table landmarks saved.";
  }

  function renderShotAnalysisSummary() {
    if (!els.shotAnalysisEventSummary) return;
    const session = shotAnalysisSession;
    if (!session) {
      els.shotAnalysisEventSummary.textContent = "No events captured.";
      els.shotAnalysisDownloadLogBtn.disabled = true;
      return;
    }
    const nativeFrameRecords = (session.nativeFrameMetadata?.batches || [])
      .reduce((count, batch) => count + (Array.isArray(batch.frames) ? batch.frames.length : 0), 0);
    const analysisFrameRecords = (session.nativeFrameMetadata?.analysisBatches || [])
      .reduce((count, batch) => count + (Array.isArray(batch.frames) ? batch.frames.length : 0), 0);
    const recordedFrameRecords = Math.max(session.frames.length, nativeFrameRecords);
    const recent = session.events.slice(-6).map(event => `${(event.monotonicMs / 1000).toFixed(3)}s  ${event.type}`).join("\n");
    els.shotAnalysisEventSummary.textContent = `${session.events.length} events · ${recordedFrameRecords} camera records · ${analysisFrameRecords} image diagnostics · ${session.imageCount} stills\n${recent || "Waiting for events…"}`;
    els.shotAnalysisDownloadLogBtn.disabled = shotAnalysisRecordingBusy();
  }

  function shotDatasetConfigFromInputs() {
    return {
      repetitions:Math.round(clamp(els.shotDatasetRepetitions?.value, 1, 20, developerSettings.datasetRepetitions || 10)),
      intervalSeconds:Math.round(clamp(els.shotDatasetInterval?.value, .7, 2, developerSettings.datasetIntervalSeconds || 1.25) * 100) / 100,
    };
  }

  function renderShotDatasetControls() {
    if (!els.shotDatasetStartBtn) return;
    const config = shotDatasetConfigFromInputs();
    const balls = DATASET_SHOT_CONDITIONS.length * config.repetitions;
    const seconds = 2.5 + Math.max(0, balls - 1) * config.intervalSeconds;
    const minutes = Math.floor(seconds / 60);
    const remainder = Math.round(seconds % 60);
    els.shotDatasetBadge.textContent = `${balls} balls`;
    els.shotDatasetSummary.textContent = `${DATASET_SHOT_CONDITIONS.length} conditions × ${config.repetitions} repetitions · ${config.intervalSeconds.toFixed(2)} s fixed interval · about ${minutes ? `${minutes}m ` : ""}${remainder}s.`;
    els.shotDatasetStartBtn.textContent = shotDatasetCaptureRunning ? "Stop dataset capture" : shotDatasetCaptureStarting ? "Preparing dataset…" : `Record ${balls}-ball dataset`;
    els.shotDatasetStartBtn.classList.toggle("running", shotDatasetCaptureRunning);
    els.shotDatasetStartBtn.disabled = (shotDatasetCaptureStarting && !shotDatasetCaptureRunning) || shotAnalysisCalibrationRunning;
    els.shotDatasetRepetitions.disabled = shotDatasetCaptureRunning || shotDatasetCaptureStarting;
    els.shotDatasetInterval.disabled = shotDatasetCaptureRunning || shotDatasetCaptureStarting;
    els.shotDatasetDownloadBtn.disabled = shotAnalysisRecordingBusy() || !shotAnalysisSession || (!shotAnalysisVideoAvailable() && !(shotAnalysisSession.clips?.length) && !shotAnalysisSession.dataset);
    els.shotAnalysisNewSessionBtn.disabled = shotDatasetCaptureRunning || shotDatasetCaptureStarting || shotSingleCaptureRunning;
    if (shotDatasetCaptureRunning && shotAnalysisSession?.dataset) {
      els.shotDatasetStatus.textContent = `${shotDatasetDelivered} / ${shotAnalysisSession.dataset.sampleCount} served-ball events captured. Keep the tripod fixed.`;
    }
  }

  function renderShotAnalysisControls() {
    if (!els.shotAnalysisDialog) return;
    const robotActive = playbackRunning || calibrationTestRunning || calibrationFeedRunning || robotIsActive();
    const stopping = robot?.phase === "stopping";
    els.shotAnalysisPlayBtn.classList.toggle("running", robotActive || stopping);
    els.shotAnalysisPlayIcon.textContent = robotActive || stopping ? "■" : "▶";
    els.shotAnalysisPlayText.textContent = stopping ? "Stopping…" : robotActive ? "Stop drill" : "Start drill";
    els.shotAnalysisPlaybackStatus.textContent = stopping ? "Waiting for Nova Ready" : robotActive ? (els.runStatus.textContent || "Drill running") : "Drill stopped";
    const cameraOn = shotAnalysisCameraOn();
    const recording = shotAnalysisRecordingActive();
    if (els.shotTrackingExposure) els.shotTrackingExposure.value = String(developerSettings.trackingExposureUs || 1000);
    if (els.shotSingleCaptureBtn) {
      els.shotSingleCaptureBtn.textContent = shotSingleCaptureRunning ? "Capturing one ball…" : "Record + fire one ball";
      els.shotSingleCaptureBtn.disabled = shotSingleCaptureRunning || shotDatasetCaptureRunning || shotDatasetCaptureStarting || shotAnalysisCalibrationRunning || recording || !cameraOn;
      els.shotSinglePreset.disabled = shotSingleCaptureRunning;
      els.shotTrackingExposure.disabled = shotSingleCaptureRunning || recording;
    }
    els.shotAnalysisCameraEmpty.hidden = cameraOn;
    els.shotAnalysisSwitchCameraBtn.disabled = !cameraOn || shotAnalysisVideoDevices.length < 2 || shotDatasetCaptureRunning || shotDatasetCaptureStarting || shotAnalysisCalibrationRunning;
    els.shotAnalysisSwitchCameraBtn.textContent = shotAnalysisVideoDevices.length > 1 ? `Switch camera · ${shotAnalysisVideoDevices.length}` : "Switch camera";
    els.shotAnalysisRecordBtn.disabled = shotSingleCaptureRunning || shotAnalysisCalibrationRunning || Boolean(shotAnalysisRecordingTransitionPromise) || !cameraOn || (!shotAnalysisNativeCameraActive && typeof MediaRecorder === "undefined");
    els.shotAnalysisRecordBtn.textContent = shotAnalysisRecordingTransitionPromise ? "Working…" : recording ? "Stop recording" : "Start recording";
    els.shotAnalysisRecordBtn.classList.toggle("recording", recording);
    els.shotAnalysisSnapshotBtn.disabled = !cameraOn || shotAnalysisCalibrationRunning;
    els.shotAnalysisBackgroundBtn.disabled = !cameraOn || shotAnalysisCalibrationRunning;
    els.shotAnalysisAutoCalibrateBtn.disabled = !cameraOn || recording || shotAnalysisCalibrationRunning || shotDatasetCaptureRunning || shotDatasetCaptureStarting;
    els.shotAnalysisAutoCalibrateBtn.textContent = shotAnalysisCalibrationRunning ? "Calibrating…" : "Auto-calibrate table + camera";
    els.shotAnalysisMarkTableBtn.disabled = !cameraOn || shotAnalysisCalibrationRunning;
    els.shotAnalysisResetTableBtn.disabled = shotAnalysisCalibrationRunning;
    els.shotAnalysisOverlay.classList.toggle("marking", shotAnalysisMarking);
    els.shotAnalysisLandmarkPrompt.textContent = shotAnalysisLandmarkText();
    els.shotCalibrationProgress.hidden = !shotAnalysisCalibrationRunning;
    const fitted=developerSettings.calibration?.method==="projected-model" ? developerSettings.calibration : null;
    els.shotCalibrationResult.hidden = !fitted;
    if(fitted) {
      const pose=fitted.pose||{},quality=fitted.quality||{};
      const captureSize=quality.captureSize?.width&&quality.captureSize?.height?`<span>${quality.captureSize.width}×${quality.captureSize.height} still</span>`:"";
      els.shotCalibrationResult.innerHTML = `<span>${quality.confidence||"unknown"} confidence</span><span>${fmt(quality.score*100,0)}% fit</span><span>${fmt(pose.distanceM*100,0)} cm side distance</span><span>${fmt((fitted.netStringThicknessMm||4),1)} mm net string</span>${captureSize}`;
    }
    els.shotAnalysisShowProjectionInput.checked = developerSettings.showCalibrationProjection !== false;
    els.shotAnalysisShowProjectionInput.disabled = !developerSettings.calibration;
    els.shotAnalysisCameraSide.disabled = shotAnalysisCalibrationRunning;
    els.shotAnalysisCaptureBadge.textContent = recording ? "Recording" : cameraOn ? "Camera ready" : "Idle";
    els.shotAnalysisCaptureBadge.className = `status-badge ${recording ? "warning" : cameraOn ? "success" : "neutral"}`;
    const retained = [developerSettings.retainLogs && "logs", developerSettings.retainVideo && "video/audio", developerSettings.retainImages && "images"].filter(Boolean);
    els.shotAnalysisRetentionSummary.textContent = retained.length
      ? `Retaining ${retained.join(", ")}; native video stays in private app storage until developer artifacts are cleared.`
      : "Persistent retention is off; the current session remains available until this page is closed.";
    els.shotAnalysisDownloadVideoBtn.disabled = shotAnalysisRecordingBusy() || !shotAnalysisVideoAvailable();
    renderShotDatasetControls();
    renderShotAnalysisSummary();
    drawShotAnalysisOverlay();
    if (shotAnalysisNativeCameraActive) requestAnimationFrame(updateNativeCameraViewport);
  }

  function startShotAnalysisFrameLoop() {
    const video = els.shotAnalysisVideo;
    if (!video?.requestVideoFrameCallback) return;
    if (shotAnalysisFrameCallbackId != null) video.cancelVideoFrameCallback?.(shotAnalysisFrameCallbackId);
    const onFrame = (now, metadata) => {
      if (!shotAnalysisStream) { shotAnalysisFrameCallbackId = null; return; }
      if (shotAnalysisSession && shotAnalysisRecorder?.state === "recording" && shotAnalysisSession.frames.length < 30000) {
        shotAnalysisSession.frames.push([
          Number((now - shotAnalysisSession.performanceOriginMs).toFixed(3)),
          Number(finite(metadata.mediaTime, 0).toFixed(6)),
          finite(metadata.presentedFrames, 0),
          finite(metadata.width, 0),
          finite(metadata.height, 0),
          Number.isFinite(metadata.captureTime) ? Number(metadata.captureTime.toFixed(3)) : null,
        ]);
        if (shotAnalysisSession.frames.length % 60 === 0) renderShotAnalysisSummary();
      }
      shotAnalysisFrameCallbackId = video.requestVideoFrameCallback(onFrame);
    };
    shotAnalysisFrameCallbackId = video.requestVideoFrameCallback(onFrame);
  }

  async function startShotAnalysisCamera(deviceId = "") {
    if (shotAnalysisCameraOn()) return shotAnalysisStream || { native:true };
    if (shotAnalysisCameraStartPromise) return shotAnalysisCameraStartPromise;
    shotAnalysisCameraStartPromise = startShotAnalysisCameraNow(deviceId)
      .finally(() => { shotAnalysisCameraStartPromise = null; });
    return shotAnalysisCameraStartPromise;
  }

  async function startShotAnalysisCameraNow(deviceId = "") {
    if (shotAnalysisCameraOn()) return shotAnalysisStream || { native:true };
    if (!isNativeAndroidHost()) {
      offerAndroidAppForCamera();
      throw new Error("Install the Android app to use camera capture.");
    }
    if (typeof globalThis.NativeApp?.startNativeCamera === "function") {
      const metadata = nativeJson("getCameraMetadata") || {};
      const cameras = Array.isArray(metadata.cameras) ? metadata.cameras.filter(camera => camera.lensFacing === "back") : [];
      shotAnalysisVideoDevices = cameras.map((camera, index) => {
        const focal = finite(camera.focalLengthsMm?.[0], 0);
        const fov = DeveloperShotAnalysis.cameraHorizontalFovDeg(camera, 78);
        return {
          deviceId:String(camera.cameraId),
          label:`${camera.lensFacing || "camera"} lens ${index + 1}${focal > 0 ? ` · ${fmt(focal,1)} mm` : ""} · ${fmt(fov,0)}°`,
          metadata:camera,
        };
      });
      const selected = deviceId || shotAnalysisNativeCameraId || shotAnalysisVideoDevices[0]?.deviceId || "";
      setNativeCameraUiActive(true);
      let detail;
      try {
        detail = await nativeCameraCommand("startNativeCamera", "camera-started", selected, developerSettings.captureAudio);
      } catch (error) {
        try { globalThis.NativeApp?.stopNativeCamera?.(`camera-cleanup-${Date.now()}`); } catch (_) {}
        setNativeCameraUiActive(false);
        throw error;
      }
      shotAnalysisNativeCameraActive = true;
      shotAnalysisNativeCameraId = String(detail.cameraId || selected);
      shotAnalysisNativeAppliedSettings = detail.appliedSettings || null;
      const selectedCameraMetadata = shotAnalysisVideoDevices.find(device => device.deviceId === shotAnalysisNativeCameraId)?.metadata || null;
      shotAnalysisNativeCameraInfo = selectedCameraMetadata ? { ...selectedCameraMetadata, activeFocalLengthMm:finite(detail.focalLengthMm, 0) } : null;
      shotAnalysisNativeVideoSize = { width:finite(detail.width, 1920), height:finite(detail.height, 1080) };
      shotAnalysisNativeFrameRate = finite(detail.frameRate, 30);
      shotAnalysisNativeAudioEnabled = Boolean(detail.audioEnabled);
      startNativeCameraViewportSync();
      ensureShotAnalysisSession().camera = cameraSettingsForAnalysis();
      ensureShotAnalysisSession().cameraTracks = cameraTrackDetailsForAnalysis();
      analysisLog("camera-start", { settings:cameraSettingsForAnalysis(), transport:"android-camera2", audio:developerSettings.captureAudio });
      const fov = DeveloperShotAnalysis.cameraHorizontalFovDeg(shotAnalysisNativeCameraInfo, 78);
      const stillSize = detail.stillWidth && detail.stillHeight ? ` · stills ${detail.stillWidth}×${detail.stillHeight}` : "";
      els.shotAnalysisCameraStatus.textContent = `Native Camera2 · ${shotAnalysisNativeCameraId} · ${shotAnalysisNativeVideoSize.width}×${shotAnalysisNativeVideoSize.height} @ ${shotAnalysisNativeFrameRate} fps${stillSize} · ${fmt(fov,0)}° · ${shotAnalysisNativeAudioEnabled ? "audio on" : "no audio"}`;
      if (developerSettings.calibration && !DeveloperShotAnalysis.calibrationMatchesCamera(developerSettings.calibration, shotAnalysisNativeCameraId, shotAnalysisNativeAppliedSettings?.configurationSignature)) {
        developerSettings.calibration = null;
        saveDeveloperSettings();
        toast("Camera lens or geometry settings changed. The previous table calibration was cleared.");
      }
      if (developerSettings.captureAudio && !shotAnalysisNativeAudioEnabled) toast("Camera started without audio; microphone permission is unavailable.");
      renderShotAnalysisControls();
      return { native:true };
    }
    if (!navigator.mediaDevices?.getUserMedia) throw new Error("Camera capture is unavailable in this browser.");
    const video = {
      ...(deviceId ? { deviceId:{ exact:deviceId } } : { facingMode:{ ideal:"environment" } }),
      width:{ ideal:1920 }, height:{ ideal:1080 }, frameRate:{ ideal:60, min:30 },
    };
    let stream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video, audio:developerSettings.captureAudio });
    } catch (error) {
      if (!developerSettings.captureAudio) throw error;
      stream = await navigator.mediaDevices.getUserMedia({ video, audio:false });
      toast("Camera started without audio; microphone permission was unavailable.");
    }
    shotAnalysisStream = stream;
    els.shotAnalysisVideo.srcObject = stream;
    await els.shotAnalysisVideo.play();
    shotAnalysisVideoDevices = (await navigator.mediaDevices.enumerateDevices()).filter(device => device.kind === "videoinput");
    ensureShotAnalysisSession().camera = cameraSettingsForAnalysis();
    ensureShotAnalysisSession().cameraTracks = cameraTrackDetailsForAnalysis();
    analysisLog("camera-start", { settings:cameraSettingsForAnalysis(), tracks:cameraTrackDetailsForAnalysis(), audioTracks:stream.getAudioTracks().length });
    const activeDeviceId = stream.getVideoTracks()[0]?.getSettings?.().deviceId;
    const activeDevice = shotAnalysisVideoDevices.find(device => device.deviceId === activeDeviceId);
    els.shotAnalysisCameraStatus.textContent = `${activeDevice?.label || "Rear camera"} · ${fmt(cameraSettingsForAnalysis().width,0)}×${fmt(cameraSettingsForAnalysis().height,0)} · ${fmt(cameraSettingsForAnalysis().frameRate,1)} fps · ${stream.getAudioTracks().length ? "audio on" : "no audio"}`;
    startShotAnalysisFrameLoop();
    renderShotAnalysisControls();
    return stream;
  }

  async function recoverShotAnalysisCamera(reason = "resume") {
    if (!els.shotAnalysisDialog?.open || !isNativeAndroidHost() || shotAnalysisRecoveryPromise) return;
    const nativeState = nativeJson("getNativeCameraState");
    if (shotAnalysisNativeCameraActive && nativeState && !nativeState.cameraOpen) {
      shotAnalysisNativeCameraActive = false;
      shotAnalysisNativeRecording = false;
      shotAnalysisNativeAudioEnabled = false;
      setNativeCameraUiActive(false);
    }
    if (shotAnalysisNativeCameraActive) {
      updateNativeCameraViewport();
      return;
    }
    const track = shotAnalysisStream?.getVideoTracks?.()[0];
    const needsRestart = !shotAnalysisStream || !track || track.readyState === "ended" || track.muted || !els.shotAnalysisVideo?.videoWidth;
    if (!needsRestart) {
      try { await els.shotAnalysisVideo.play(); } catch (_) {}
      return;
    }
    shotAnalysisRecoveryPromise = (async () => {
      const selectedDeviceId = shotAnalysisNativeCameraId || track?.getSettings?.().deviceId || "";
      analysisLog("camera-recover", { reason, previousState:track?.readyState || "missing", muted:Boolean(track?.muted) });
      if (shotAnalysisRecorder?.state === "recording") await stopShotAnalysisRecording();
      await stopShotAnalysisCamera();
      try {
        await startShotAnalysisCamera(selectedDeviceId);
        els.shotAnalysisCameraStatus.textContent = "Camera resumed.";
      } catch (error) {
        analysisLog("camera-recover-error", { message:error.message });
        els.shotAnalysisCameraStatus.textContent = `Camera unavailable after resume: ${error.message}`;
      }
    })().finally(() => { shotAnalysisRecoveryPromise = null; });
    await shotAnalysisRecoveryPromise;
  }

  async function stopShotAnalysisCamera() {
    if (shotAnalysisCameraStartPromise) {
      try { await shotAnalysisCameraStartPromise; } catch (_) {}
    }
    if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) await stopShotAnalysisRecording();
    if (shotAnalysisNativeCameraActive) {
      analysisLog("camera-stop", { settings:cameraSettingsForAnalysis(), transport:"android-camera2" });
      await nativeCameraCommand("stopNativeCamera", "camera-stopped");
      shotAnalysisNativeCameraActive = false;
      shotAnalysisNativeAudioEnabled = false;
      shotAnalysisNativeAppliedSettings = null;
      setNativeCameraUiActive(false);
      els.shotAnalysisCameraStatus.textContent = "Camera off.";
      shotAnalysisMarking = false;
      renderShotAnalysisControls();
      return;
    }
    if (!shotAnalysisStream) return;
    analysisLog("camera-stop", { settings:cameraSettingsForAnalysis() });
    shotAnalysisStream.getTracks().forEach(track => track.stop());
    shotAnalysisStream = null;
    els.shotAnalysisVideo.pause();
    els.shotAnalysisVideo.srcObject = null;
    if (shotAnalysisFrameCallbackId != null) els.shotAnalysisVideo.cancelVideoFrameCallback?.(shotAnalysisFrameCallbackId);
    shotAnalysisFrameCallbackId = null;
    shotAnalysisMarking = false;
    els.shotAnalysisCameraStatus.textContent = "Camera off.";
    renderShotAnalysisControls();
  }

  async function switchShotAnalysisCamera() {
    try {
      if (shotAnalysisNativeCameraActive) {
        const currentIndex = shotAnalysisVideoDevices.findIndex(device => device.deviceId === shotAnalysisNativeCameraId);
        const next = shotAnalysisVideoDevices[(currentIndex + 1 + shotAnalysisVideoDevices.length) % shotAnalysisVideoDevices.length];
        if (!next || next.deviceId === shotAnalysisNativeCameraId) return;
        await stopShotAnalysisCamera();
        await startShotAnalysisCamera(next.deviceId);
        toast(`Using ${next.label || "next camera"}`);
        return;
      }
      if (!shotAnalysisStream) return await startShotAnalysisCamera();
      const currentId = shotAnalysisStream.getVideoTracks()[0]?.getSettings?.().deviceId || "";
      const currentIndex = shotAnalysisVideoDevices.findIndex(device => device.deviceId === currentId);
      const next = shotAnalysisVideoDevices[(currentIndex + 1 + shotAnalysisVideoDevices.length) % shotAnalysisVideoDevices.length];
      if (!next || next.deviceId === currentId) return;
      await stopShotAnalysisCamera();
      await startShotAnalysisCamera(next.deviceId);
      toast(`Using ${next.label || "next camera"}`);
    } catch (error) {
      analysisLog("camera-error", { message:error.message });
      toast(`Camera could not start: ${error.message}`);
      els.shotAnalysisCameraStatus.textContent = `Camera unavailable: ${error.message}`;
    }
  }

  async function startShotAnalysisRecording(captureId = "") {
    if (!shotAnalysisCameraOn()) await startShotAnalysisCamera();
    if (shotAnalysisNativeCameraActive) {
      if (shotAnalysisNativeRecording) return;
      ensureShotAnalysisSession();
      shotAnalysisActiveCaptureId = captureId || `${shotAnalysisSession.id}-clip-${String((shotAnalysisSession.clips?.length || 0) + 1).padStart(3, "0")}`;
      shotAnalysisVideoBlob = null;
      shotAnalysisNativeVideoName = "";
      shotAnalysisNativeVideoBytes = 0;
      shotAnalysisNativeVideoMimeType = "video/mp4";
      if (typeof globalThis.NativeApp?.setNativeTrackingProfile === "function") {
        await nativeCameraCommand("setNativeTrackingProfile", "camera-profile-applied", true, developerSettings.trackingExposureUs || 1000);
      }
      const operation = nativeCameraCommand("startNativeRecording", "recording-started", shotAnalysisActiveCaptureId);
      shotAnalysisRecordingTransitionPromise = operation;
      renderShotAnalysisControls();
      let detail;
      try { detail = await operation; }
      finally {
        if (shotAnalysisRecordingTransitionPromise === operation) shotAnalysisRecordingTransitionPromise = null;
        renderShotAnalysisControls();
      }
      shotAnalysisNativeRecording = true;
      shotAnalysisNativeAudioEnabled = Boolean(detail.audioEnabled);
      shotAnalysisNativeVideoSize = { width:finite(detail.width, shotAnalysisNativeVideoSize.width), height:finite(detail.height, shotAnalysisNativeVideoSize.height) };
      shotAnalysisNativeFrameRate = finite(detail.frameRate, shotAnalysisNativeFrameRate);
      startNativeMotionCapture();
      analysisLog("recording-start", { captureId:shotAnalysisActiveCaptureId, mimeType:"video/mp4", audioFormat:detail.audioFormat || null, analysisSize:{ width:detail.analysisWidth || null, height:detail.analysisHeight || null }, camera:cameraSettingsForAnalysis(), nativeMotionCapture:nativeMotionCaptureActive, transport:"android-camera2" });
      renderShotAnalysisControls();
      return;
    }
    if (typeof MediaRecorder === "undefined") throw new Error("Video recording is unavailable in this browser.");
    if (shotAnalysisRecorder?.state === "recording") return;
    ensureShotAnalysisSession();
    shotAnalysisRecorderChunks = [];
    shotAnalysisVideoBlob = null;
    shotAnalysisNativeVideoName = "";
    shotAnalysisNativeVideoBytes = 0;
    const mimeType = DeveloperShotAnalysis.preferredRecorderMimeType(MediaRecorder);
    const options = mimeType ? { mimeType, videoBitsPerSecond:6_000_000 } : { videoBitsPerSecond:6_000_000 };
    shotAnalysisRecorder = new MediaRecorder(shotAnalysisStream, options);
    shotAnalysisRecorder.addEventListener("dataavailable", event => { if (event.data?.size) shotAnalysisRecorderChunks.push(event.data); });
    shotAnalysisRecorder.start(1000);
    startNativeMotionCapture();
    analysisLog("recording-start", { mimeType:shotAnalysisRecorder.mimeType, camera:cameraSettingsForAnalysis(), nativeMotionCapture:nativeMotionCaptureActive });
    renderShotAnalysisControls();
  }

  async function acceptNativeRecording(detail, reason = "recording-stop") {
    if (!detail?.url) throw new Error("Native recording did not produce a media file.");
    appendNativeFrameMetadata(nativeJson("drainNativeFrameMetadata"));
    shotAnalysisNativeVideoName = decodeURIComponent(new URL(detail.url).pathname.split("/").pop() || "");
    shotAnalysisNativeVideoBytes = Math.max(0, finite(detail.bytes, 0));
    shotAnalysisNativeVideoMimeType = String(detail.mimeType || "video/mp4");
    if (!shotAnalysisNativeVideoName || !shotAnalysisNativeVideoBytes) throw new Error("Native recording produced an empty media file.");
    const video = {
      mimeType:shotAnalysisNativeVideoMimeType,
      bytes:shotAnalysisNativeVideoBytes,
      transport:"android-camera2",
      storage:"native-app-storage",
      sourceName:shotAnalysisNativeVideoName,
      interrupted:reason !== "recording-stop",
    };
    const audio = detail.pcmAudio && typeof detail.pcmAudio === "object" ? safeAnalysisValue(detail.pcmAudio) : null;
    if (shotAnalysisSession) {
      shotAnalysisSession.video = video;
      shotAnalysisSession.clips ||= [];
      shotAnalysisSession.clips.push({
        id:shotAnalysisActiveCaptureId || `${shotAnalysisSession.id}-clip-${String(shotAnalysisSession.clips.length + 1).padStart(3, "0")}`,
        createdAt:new Date().toISOString(),
        video,
        audio,
      });
    }
    analysisLog(reason, { captureId:shotAnalysisActiveCaptureId, mimeType:shotAnalysisNativeVideoMimeType, bytes:shotAnalysisNativeVideoBytes, pcmBytes:audio?.pcmBytes || 0, transport:"android-camera2", storage:"native-app-storage" });
    shotAnalysisActiveCaptureId = "";
    await persistShotAnalysisSession(reason);
    renderShotAnalysisControls();
    return shotAnalysisSession?.video || null;
  }

  async function stopShotAnalysisRecording() {
    if (shotAnalysisRecordingTransitionPromise) {
      try { await shotAnalysisRecordingTransitionPromise; } catch (_) {}
    }
    if (shotAnalysisNativeRecording) {
      stopNativeMotionCapture();
      const operation = nativeCameraCommand("stopNativeRecording", "recording-stopped");
      shotAnalysisRecordingTransitionPromise = operation;
      renderShotAnalysisControls();
      return operation.then(async detail => {
        shotAnalysisNativeRecording = false;
        return acceptNativeRecording(detail);
      }).catch(error => {
        shotAnalysisNativeRecording = false;
        renderShotAnalysisControls();
        throw error;
      }).finally(() => {
        if (shotAnalysisRecordingTransitionPromise === operation) shotAnalysisRecordingTransitionPromise = null;
        renderShotAnalysisControls();
      });
    }
    if (!shotAnalysisRecorder || shotAnalysisRecorder.state === "inactive") return Promise.resolve(shotAnalysisVideoBlob);
    stopNativeMotionCapture();
    return new Promise(resolve => {
      const recorder = shotAnalysisRecorder;
      recorder.addEventListener("stop", async () => {
        shotAnalysisVideoBlob = new Blob(shotAnalysisRecorderChunks, { type:recorder.mimeType || "video/webm" });
        if (shotAnalysisSession) shotAnalysisSession.video = { mimeType:shotAnalysisVideoBlob.type, bytes:shotAnalysisVideoBlob.size };
        analysisLog("recording-stop", { mimeType:shotAnalysisVideoBlob.type, bytes:shotAnalysisVideoBlob.size, chunks:shotAnalysisRecorderChunks.length });
        if (developerSettings.retainVideo && shotAnalysisSession && shotAnalysisVideoBlob.size) {
          try {
            await DeveloperShotAnalysis.putArtifact({
              id:`${shotAnalysisSession.id}-video`, sessionId:shotAnalysisSession.id, kind:"video",
              createdAt:new Date().toISOString(), mimeType:shotAnalysisVideoBlob.type, bytes:shotAnalysisVideoBlob.size, blob:shotAnalysisVideoBlob,
            });
          } catch (error) {
            analysisLog("storage-error", { message:error.message, artifact:"video" });
          }
        }
        await persistShotAnalysisSession("recording-stop");
        renderShotAnalysisControls();
        resolve(shotAnalysisVideoBlob);
      }, { once:true });
      recorder.stop();
      renderShotAnalysisControls();
    });
  }

  async function toggleShotAnalysisRecording() {
    try {
      if (shotAnalysisRecordingActive()) await stopShotAnalysisRecording();
      else await startShotAnalysisRecording();
    } catch (error) {
      analysisLog("recording-error", { message:error.message });
      toast(`Recording failed: ${error.message}`);
    }
  }

  function videoFrameBlob(type = "image/jpeg", quality = .9) {
    return new Promise((resolve, reject) => {
      const video = els.shotAnalysisVideo;
      if (!shotAnalysisStream || !video.videoWidth || !video.videoHeight) { reject(new Error("The camera has not produced a frame yet.")); return; }
      const canvas = document.createElement("canvas");
      canvas.width = video.videoWidth;
      canvas.height = video.videoHeight;
      canvas.getContext("2d").drawImage(video, 0, 0);
      canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error("Could not encode the camera frame.")), type, quality);
    });
  }

  async function captureShotAnalysisImage(kind = "still") {
    try {
      const session = ensureShotAnalysisSession();
      const index = session.imageCount + 1;
      let blob;
      let nativeMediaName = "";
      let nativeDetail = null;
      if (shotAnalysisNativeCameraActive) {
        nativeDetail = await nativeCameraCommand("captureNativeStill", "still-captured", `${session.id}-${kind}-${index}`);
        if(nativeDetail.appliedSettings) shotAnalysisNativeAppliedSettings=nativeDetail.appliedSettings;
        const response = await fetch(nativeDetail.url);
        if (!response.ok) throw new Error(`Could not read native still (${response.status}).`);
        blob = await response.blob();
        nativeMediaName = decodeURIComponent(new URL(nativeDetail.url).pathname.split("/").pop() || "");
      } else {
        blob = await videoFrameBlob();
      }
      const metadata = { id:`${session.id}-${kind}-${index}`, sessionId:session.id, kind, createdAt:new Date().toISOString(), mimeType:blob.type, bytes:blob.size, nativeMediaName, source:nativeDetail?.source||"browser-video-frame", width:nativeDetail?.width||0, height:nativeDetail?.height||0, appliedSettings:safeAnalysisValue(nativeDetail?.appliedSettings||null) };
      session.imageCount = index;
      shotAnalysisImages.push({ ...metadata, blob });
      if (shotAnalysisImages.length > 20) shotAnalysisImages.shift();
      analysisLog("image-capture", metadata);
      if (developerSettings.retainImages) {
        await DeveloperShotAnalysis.putArtifact({ ...metadata, blob });
        await persistShotAnalysisSession(`image-${kind}`);
        toast(`${kind === "background" ? "Background" : "Still"} saved to developer artifacts.`);
      } else {
        toast(`${kind === "background" ? "Background" : "Still"} captured in this session; persistent image retention is off.`);
      }
      renderShotAnalysisControls();
      return metadata;
    } catch (error) {
      toast(`Could not capture image: ${error.message}`);
      analysisLog("image-capture-error", { kind, message:error.message });
      return null;
    }
  }

  function setShotCalibrationProgress({ fraction = 0, message = "Preparing calibration…", detail = "Keep the phone and table clear while frames are collected." } = {}) {
    if (!els.shotCalibrationProgress) return;
    els.shotCalibrationProgress.hidden = !shotAnalysisCalibrationRunning;
    els.shotCalibrationProgressBar.value = clamp(fraction, 0, 1, 0);
    els.shotCalibrationProgressValue.textContent = `${Math.round(clamp(fraction,0,1,0)*100)}%`;
    els.shotCalibrationProgressTitle.textContent = message;
    els.shotCalibrationProgressDetail.textContent = detail;
  }

  async function calibrationImageDataFromBlob(blob, maximumWidth = 640, sourceSize = null) {
    const sourceWidth=finite(sourceSize?.width,0),sourceHeight=finite(sourceSize?.height,0);
    const resizeWidth=sourceWidth>maximumWidth?maximumWidth:sourceWidth;
    const resizeHeight=resizeWidth&&sourceHeight?Math.max(1,Math.round(sourceHeight*resizeWidth/sourceWidth)):0;
    let bitmap;
    try {
      bitmap = resizeWidth
        ? await createImageBitmap(blob,{resizeWidth,resizeHeight,resizeQuality:"high"})
        : await createImageBitmap(blob);
    } catch (_) { bitmap = await createImageBitmap(blob); }
    try {
      const width = Math.min(maximumWidth, bitmap.width);
      const height = Math.max(1, Math.round(bitmap.height * width / Math.max(1, bitmap.width)));
      const canvas = typeof OffscreenCanvas === "function" ? new OffscreenCanvas(width,height) : Object.assign(document.createElement("canvas"),{width,height});
      const context = canvas.getContext("2d", { willReadFrequently:true });
      context.drawImage(bitmap,0,0,width,height);
      return context.getImageData(0,0,width,height);
    } finally {
      bitmap.close?.();
    }
  }

  async function captureShotCalibrationFrame() {
    if (shotAnalysisNativeCameraActive) {
      const captureId = `auto-calibration-${Date.now()}`;
      if(typeof NativeApp?.detectNativeCalibrationLines!=="function" || typeof NativeApp?.captureNativeCalibrationStill!=="function") throw new Error("Update the Android app to use line-RANSAC calibration.");
      const metered=nativeJson("getNativeCameraState")?.appliedSettings||{};
      const isoRange=shotAnalysisNativeCameraInfo?.sensitivityIsoRange,range=shotAnalysisNativeCameraInfo?.exposureTimeRangeNs;
      if(!isoRange||!range||!shotAnalysisNativeCameraInfo?.intrinsicCalibration)throw new Error("Camera2 exposure ranges and intrinsics are required for RANSAC calibration.");
      const product=metered.exposureTimeNs*metered.iso;
      if(!(product>0))throw new Error("Wait for the camera to meter exposure before calibrating.");
      const sensitivities=[...new Set([isoRange.lower,100,200,400].map(v=>Math.round(clamp(v,isoRange.lower,isoRange.upper))))].sort((a,b)=>a-b);
      const iso=sensitivities.find(v=>product/v<=250000000)??sensitivities.at(-1);
      const exposureTimeNs=Math.round(clamp(product/iso,range.lower,Math.min(range.upper,250000000)));
      const detail = await nativeCameraCommand("captureNativeCalibrationStill", "still-captured", captureId,JSON.stringify({exposureTimeNs,iso,focusDistanceDiopters:metered.focusDistanceDiopters,unrotated:true}));
      const sourceName = decodeURIComponent(new URL(detail.url).pathname.split("/").pop() || "");
      if (detail.width !== 3840 || detail.height !== 2160) {
        throw new Error("Calibration requires a native 3840 × 2160 still.");
      }
      const applied = detail.appliedSettings || {};
      if (applied.distortionCorrectionMode != null && applied.distortionCorrectionMode !== 0) {
        throw new Error("Camera applied distortion correction; calibration requires uncorrected sensor geometry.");
      }
      if (detail.appliedSettings) shotAnalysisNativeAppliedSettings = applied;
      // The detector makes a temporary working copy. Keep the Camera2 JPEG intact.
      const lines = await nativeCameraCommand("detectNativeCalibrationLines", "calibration-lines-ready", sourceName, JSON.stringify({
        intrinsicCalibration: applied.intrinsicCalibration || shotAnalysisNativeCameraInfo.intrinsicCalibration,
        cropRegion: applied.cropRegion,
        distortion: applied.distortion || shotAnalysisNativeCameraInfo.distortion || null,
      }));
      return {detail, lines, rectifiedSourceName:lines.sourceName};
    }
    throw new Error("Table calibration requires native 4K still capture.");
  }

  function calibrationInitialPose(table) {
    const distanceM = developerSettings.cameraDistanceCm/100;
    const heightAboveTableM = table.netHeight + developerSettings.cameraHeightAboveNetCm/100;
    const baseDown = Math.atan2(heightAboveTableM,distanceM+table.width/2)*180/Math.PI;
    return {
      alongM:developerSettings.calibration?.pose?.alongM || 0,
      distanceM,
      heightAboveTableM,
      yawDeg:developerSettings.calibration?.pose?.yawDeg || 0,
      downDeg:baseDown+developerSettings.cameraPitchDeg,
      rollDeg:developerSettings.calibration?.pose?.rollDeg || 0,
      fovScale:developerSettings.calibration?.pose?.fovScale || 1,
      netStringThicknessM:(developerSettings.calibration?.netStringThicknessMm || 4)/1000,
    };
  }

  function fittedCalibrationLandmarks(pose, image, table, cameraModel = null) {
    const geometry = CameraExtrinsicCalibration.modelGeometry(pose, {
      width:image.width,
      height:image.height,
      horizontalFovDeg:DeveloperShotAnalysis.cameraHorizontalFovDeg(shotAnalysisNativeCameraInfo,78),
      ...(cameraModel||developerSettings.calibration?.cameraIntrinsics||{}),
    },table,developerSettings.cameraSide);
    const cornerOrder = developerSettings.cameraSide === "right" ? [0,1,2,3] : [1,0,3,2];
    const netOrder = developerSettings.cameraSide === "right" ? [1,0] : [0,1];
    const points = cornerOrder.map(index=>geometry.corners[index]).concat(netOrder.map(index=>geometry.netTopPoints[index]));
    if (points.some(point=>!point)) throw new Error("The fitted table extends behind the camera. Reframe the whole table and try again.");
    return points
      .map(point=>({x:point.x/image.width,y:point.y/image.height}));
  }

  async function autoCalibrateShotAnalysis() {
    if (shotAnalysisCalibrationRunning || !shotAnalysisCameraOn() || shotAnalysisRecordingBusy() || shotDatasetCaptureRunning) return;
    shotAnalysisCalibrationRunning = true;
    lastCameraCalibrationError=null;
    shotAnalysisMarking = false;
    renderShotAnalysisControls();
    setShotCalibrationProgress({fraction:.01,message:"Checking camera stability…"});
    analysisLog("table-auto-calibration-start",{cameraSide:developerSettings.cameraSide});
    const temporaryMotionCapture = !nativeMotionCaptureActive && isNativeAndroidHost();
    let motionBatch = null;
    let profileLocked = false;
    const captures=[];
    try {
      if (temporaryMotionCapture) nativeJson("startMotionCapture",`table-calibration-${Date.now()}`);
      await new Promise(resolve=>setTimeout(resolve,700));
      if(shotAnalysisNativeCameraActive&&typeof globalThis.NativeApp?.setNativeCalibrationProfile==="function") {
        const profile=await nativeCameraCommand("setNativeCalibrationProfile","camera-profile-applied",true);
        profileLocked=true;
        if(profile.appliedSettings) shotAnalysisNativeAppliedSettings=profile.appliedSettings;
      }
      setShotCalibrationProgress({fraction:.03,message:"Capturing one long-exposure 4K still…",detail:"Keep the tripod still while the camera exposes the image."});
      captures.push(await captureShotCalibrationFrame());
      if (temporaryMotionCapture) motionBatch=nativeJson("stopMotionCapture");
      const motionSamples=motionBatch?.samples||[];
      const stability=CameraExtrinsicCalibration.motionStability(motionSamples,shotAnalysisSession?.motion?.sampleLayout||[]);
      if(stability.gyroSamples>=4&&!stability.stable) throw new Error("The phone moved during calibration. Keep the tripod still and try again.");
      const gravityConstraint=CameraExtrinsicCalibration.gravityOrientation(
        motionSamples,
        shotAnalysisSession?.motion?.sampleLayout||[],
        finite(shotAnalysisNativeCameraInfo?.sensorOrientationDeg,finite(globalThis.screen?.orientation?.angle,0)),
      );
      if(!gravityConstraint) throw new Error("Gravity orientation was unavailable. Keep the phone still and try calibration again.");
      if(Math.abs(gravityConstraint.rollDeg)>20||gravityConstraint.downDeg< -25||gravityConstraint.downDeg>65)throw new Error("Use a roughly level landscape side view for calibration.");
      const table=library.calibration?.table||{length:2.74,width:1.525,netHeight:.1525};
      const reference=captures[0],detected=reference.lines;
      if(!detected)throw new Error("Native table-line detection is unavailable.");
      const calibratedCamera={...detected.camera,distortion:[0,0,0,0,0]};
      const ransacCamera=CameraExtrinsicCalibration.cameraIntrinsics(calibratedCamera,detected.width,detected.height);
      const ransacInput={width:detected.width,height:detected.height,camera:ransacCamera,lines:detected.lines,up:gravityConstraint.cameraGravity.map(v=>-v)};
      setShotCalibrationProgress({fraction:.21,message:"Finding a table from line consensus…",detail:"Testing perimeter stripes, center stripe, table seam and net tape."});
      const ransac=await CameraLineRansac.fit(ransacInput,{table,trials:300,onProgress:update=>setShotCalibrationProgress({fraction:.21+.23*update.fraction,message:update.message}),yieldFn:()=>new Promise(resolve=>setTimeout(resolve,0))});
      const candidates=ransac.candidates.map(c=>CameraLineRansac.toPose(c,developerSettings.cameraSide,table)).filter(p=>p.distanceM>=.08&&Math.abs(p.alongM)<=2&&Math.abs(p.yawDeg)<=65);
      if(!candidates.length)throw new Error("RANSAC found no supported side-view pose. Inspect the visible table lines.");
      const consensus=CameraLineRansac.poseEvaluator(ransacInput,developerSettings.cameraSide,table);
      if(typeof globalThis.NativeApp?.prepareNativeCalibrationFeatures!=="function")throw new Error("Update the Android app for prototype feature preparation.");
      const prototypeCamera={...calibratedCamera,width:detected.sourceWidth,height:detected.sourceHeight};
      const seeds=candidates.map(p=>CameraPrototypeRefinement.parametersFromPose(p,prototypeCamera,developerSettings.cameraSide).parameters);
      const anchorConsensus=consensus(candidates[0]).score;
      const fitted=await CameraPrototypeRefinement.refine({camera:prototypeCamera,up:ransacInput.up,samples:CameraPrototypeModel,candidates:seeds,anchorParameters:seeds[0],globalPriors:false,
        // Retain line evidence (including net and seam) while the unchanged
        // surface-only direct objective refines the stripes.
        acceptCandidate:p=>consensus(CameraPrototypeRefinement.toPose(p,ransacInput.up,prototypeCamera,developerSettings.cameraSide)).score>=anchorConsensus-.15,
        loadLevel:async width=>{
          const features=await nativeCameraCommand("prepareNativeCalibrationFeatures","calibration-features-ready",reference.rectifiedSourceName,width);
          try{
            const response=await fetch(features.url);if(!response.ok)throw new Error("Could not read prototype feature maps");
            const buffer=await response.arrayBuffer(),count=features.width*features.height;
            if(buffer.byteLength!==count*5*4)throw new Error("Invalid native feature-map size");
            const frame={...features,sampling_mode:width<=816?'linear':'bilinear'};
            ['gray','gradient_x','gradient_y','table_probability','surface_clear'].forEach((name,i)=>frame[name]=new Float32Array(buffer,i*count*4,count));return frame;
          }finally{globalThis.NativeApp?.deleteNativeCaptureMedia?.(features.sourceName);}
        },
        onProgress:update=>setShotCalibrationProgress({fraction:.44+.54*update.fraction,message:update.message,detail:'Original paired-stripe cost and bounded Powell; final level uses the source still resolution.'}),
        yieldFn:()=>new Promise(resolve=>setTimeout(resolve,0)),
      });
      const fittedPose=CameraPrototypeRefinement.toPose(fitted.parameters,ransacInput.up,prototypeCamera,developerSettings.cameraSide);
      const fineImage={width:detected.sourceWidth,height:detected.sourceHeight};
      const result={pose:fittedPose,colourModel:null,quality:{algorithm:fitted.method,objective:fitted.objective,score:-fitted.cost,confidence:'low',validated:false,
        selectedStage:fitted.selectedStage,anchorConsensus,selectedConsensus:consensus(fittedPose).score,
        refinementLevels:fitted.levels,selection:fitted.selection,captureSize:fineImage,refinementSize:fineImage,captureSource:reference.detail.source,gravity:gravityConstraint,
        originalStill:{sourceName:reference.detail.sourceName, width:reference.detail.width, height:reference.detail.height, camera:detected.camera, appliedSettings:reference.detail.appliedSettings},
        captureProfiles:captures.map(c=>c.detail.appliedSettings)}};
      const ambiguousCandidate=true;
      if(profileLocked) {
        const profile=await nativeCameraCommand("setNativeCalibrationProfile","camera-profile-applied",false);
        profileLocked=false;
        if(profile.appliedSettings) shotAnalysisNativeAppliedSettings=profile.appliedSettings;
      }
      const landmarks=fittedCalibrationLandmarks(result.pose,fineImage,table,detected.camera);
      const homography=DeveloperShotAnalysis.tableHomography(landmarks,table,developerSettings.cameraSide);
      developerSettings.calibration={
        coordinateVersion:3,
        landmarks,homography,method:"projected-model",pose:result.pose,quality:{...result.quality,motion:stability},colourModel:result.colourModel,
        netStringThicknessMm:result.pose.netStringThicknessM*1000,
        camera:cameraSettingsForAnalysis(),cameraIntrinsics:detected.camera,ransac:{...ransac,input:ransacInput},cameraSide:developerSettings.cameraSide,updatedAt:new Date().toISOString(),
      };
      developerSettings.showCalibrationProjection=true;
      developerSettings.cameraDistanceCm=Math.round(result.pose.distanceM*100/10)*10;
      developerSettings.cameraHeightAboveNetCm=Math.round((result.pose.heightAboveTableM-table.netHeight)*100/5)*5;
      const baseDown=Math.atan2(result.pose.heightAboveTableM,result.pose.distanceM+table.width/2)*180/Math.PI;
      developerSettings.cameraPitchDeg=Math.round(clamp(result.pose.downDeg-baseDown,-15,20,0));
      saveDeveloperSettings();
      analysisLog("table-auto-calibration",developerSettings.calibration);
      await persistShotAnalysisSession("table-auto-calibration");
      setShotCalibrationProgress({fraction:1,message:"Calibration fit complete.",detail:"Inspect the projected table and net string over the camera image."});
      toast(ambiguousCandidate ? "Prototype table fit ready · inspect the projection" : `Camera/table calibration fitted · ${result.quality.confidence} confidence`);
    } catch(error) {
      if(temporaryMotionCapture&&motionBatch==null) try { nativeJson("stopMotionCapture"); } catch(_) {}
      analysisLog("table-auto-calibration-error",{message:error.message});
      lastCameraCalibrationError=error.message;
      toast(error.message);
    } finally {
      if(profileLocked) try {
        const profile=await nativeCameraCommand("setNativeCalibrationProfile","camera-profile-applied",false);
        if(profile.appliedSettings) shotAnalysisNativeAppliedSettings=profile.appliedSettings;
      } catch(_) {}
      for(const capture of captures)if(capture.rectifiedSourceName)try{globalThis.NativeApp?.deleteNativeCaptureMedia?.(capture.rectifiedSourceName);}catch(_){}
      shotAnalysisCalibrationRunning=false;
      renderDeveloperSettings();
      renderShotAnalysisControls();
      drawShotAnalysisOverlay();
    }
  }

  function beginShotAnalysisLandmarks() {
    if (!shotAnalysisCameraOn()) return;
    shotAnalysisWorkingLandmarks = [];
    shotAnalysisMarking = true;
    analysisLog("table-marking-start");
    renderShotAnalysisControls();
  }

  function handleShotAnalysisLandmark(event) {
    if (!shotAnalysisMarking || !shotAnalysisCameraOn()) return;
    const rect = els.shotAnalysisOverlay.getBoundingClientRect();
    const content = shotAnalysisVideoContentRect();
    const x = (event.clientX - rect.left - content.x) / content.width;
    const y = (event.clientY - rect.top - content.y) / content.height;
    if (x < 0 || x > 1 || y < 0 || y > 1) { toast("Tap inside the camera image."); return; }
    shotAnalysisWorkingLandmarks.push({ x, y });
    if (shotAnalysisWorkingLandmarks.length >= 4) {
      try {
        const homography = DeveloperShotAnalysis.tableHomography(shotAnalysisWorkingLandmarks, library.calibration.table, developerSettings.cameraSide);
        developerSettings.calibration = {
          landmarks:shotAnalysisWorkingLandmarks.slice(), homography,
          camera:cameraSettingsForAnalysis(), cameraSide:developerSettings.cameraSide, updatedAt:new Date().toISOString(),
        };
        saveDeveloperSettings();
      } catch (error) {
        toast(error.message);
      }
    }
    if (shotAnalysisWorkingLandmarks.length >= DeveloperShotAnalysis.LANDMARK_KEYS.length) {
      shotAnalysisMarking = false;
      analysisLog("table-calibration", developerSettings.calibration);
      void persistShotAnalysisSession("table-calibration");
      toast("Camera/table landmarks saved.");
    }
    renderShotAnalysisControls();
  }

  function resetShotAnalysisLandmarks() {
    developerSettings.calibration = null;
    shotAnalysisWorkingLandmarks = [];
    shotAnalysisMarking = false;
    saveDeveloperSettings();
    analysisLog("table-calibration-reset");
    renderShotAnalysisControls();
  }

  function analysisShotSnapshot(shot) {
    if (!shot?.params) return null;
    const prediction = predictTrajectory(shot.params, calibrationAtPose(currentRobotPose()), { serve:shot.nodeType === "serve", includePostBounce:true });
    const landing = shot.nodeType === "serve" ? prediction.secondBounce : prediction.landing;
    return {
      drillId:shot.drillId, nodeId:shot.nodeId, label:shot.label, nodeType:shot.nodeType,
      params:safeAnalysisValue(shot.params), baseParams:safeAnalysisValue(shot.baseParams),
      wheelA:shot.wheelA, wheelB:shot.wheelB, encodedDelay:shot.encodedDelay,
      desiredDelay:shot.desiredDelay, frequencyHz:shot.frequencyHz,
      logicalSet:shot.logicalSet, sourceIndex:shot.sourceIndex,
      timingMode:shot.timingMode, timingSpec:safeAnalysisValue(shot.timingSpec),
      variationApplied:Boolean(shot.variationApplied), variationResult:safeAnalysisValue(shot.variationResult),
      packedRecord:safeAnalysisValue(shot.record),
      modeled:{
        landing:landing ? { x:landing.x, y:landing.y, t:landing.t } : null,
        netClearanceM:prediction.net?.clearanceM ?? null,
        status:prediction.status,
      },
    };
  }

  function downloadBlobFile(filename, blob) {
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  function downloadShotAnalysisLog() {
    if (!shotAnalysisSession) return;
    const filename = `${shotAnalysisSession.id}.json`;
    const content = JSON.stringify(shotAnalysisLogObject(), null, 2);
    if (typeof globalThis.NativeApp?.exportTextFile === "function") {
      globalThis.NativeApp.exportTextFile(filename, "application/json", content);
      return;
    }
    downloadTextFile(filename, content, "application/json");
  }

  function downloadShotAnalysisVideo() {
    if (!shotAnalysisVideoAvailable() || !shotAnalysisSession) return;
    const mimeType = shotAnalysisNativeVideoName ? shotAnalysisNativeVideoMimeType : shotAnalysisVideoBlob.type;
    const extension = mimeType.includes("mp4") ? "mp4" : "webm";
    const filename = `${shotAnalysisSession.id}.${extension}`;
    if (shotAnalysisNativeVideoName && typeof globalThis.NativeApp?.exportNativeMedia === "function") {
      globalThis.NativeApp.exportNativeMedia(shotAnalysisNativeVideoName, filename, mimeType || "video/mp4");
      return;
    }
    if (shotAnalysisVideoBlob) downloadBlobFile(filename, shotAnalysisVideoBlob);
  }

  async function openShotAnalysis({ focusDataset = false } = {}) {
    if (!developerSettings.enabled) return;
    if (drillRecordingRun || drillPreview) { toast("Stop drill recording or close the preview first."); return; }
    if (!isNativeAndroidHost()) {
      offerAndroidAppForCamera();
      return;
    }
    ensureShotAnalysisSession();
    try { globalThis.NativeApp?.enterShotAnalysisLandscape?.(); } catch (_) {}
    renderShotAnalysisControls();
    els.shotAnalysisDialog.showModal();
    setTimeout(drawShotAnalysisOverlay, 0);
    try {
      await startShotAnalysisCamera();
      if (focusDataset) setTimeout(() => els.shotAnalysisDataset.scrollIntoView({ behavior:"smooth", block:"start" }), 100);
    } catch (error) {
      analysisLog("camera-error", { message:error.message });
      els.shotAnalysisCameraStatus.textContent = `Camera unavailable: ${error.message}`;
    }
  }

  async function closeShotAnalysis() {
    if (shotSingleCaptureRunning) {
      toast("The single-ball pilot is still recording. Wait a few seconds for the clip to finish.");
      return;
    }
    if (shotAnalysisCalibrationRunning) {
      toast("Calibration is still fitting the table. Keep the phone still for a few more seconds.");
      return;
    }
    let closeError = null;
    try {
      if (shotDatasetCaptureRunning) {
        if (pendingRobotReason === "Record dataset") clearPendingRobotAction();
        shotDatasetRequestedFinishReason = "dialog-close";
        await stopPlayback();
        await shotDatasetFinalizeAction?.(shotDatasetRequestedFinishReason);
        if (shotDatasetFinalizePromise) await shotDatasetFinalizePromise;
      }
      if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) await stopShotAnalysisRecording();
      if (shotAnalysisInterruptedRecordingPromise) await shotAnalysisInterruptedRecordingPromise;
    } catch (error) {
      closeError = error;
      analysisLog("capture-close-error", { message:error.message });
    } finally {
      try { await stopShotAnalysisCamera(); }
      catch (error) {
        closeError ||= error;
        try { globalThis.NativeApp?.stopNativeCamera?.(`camera-force-close-${Date.now()}`); } catch (_) {}
      }
      await persistShotAnalysisSession("dialog-close");
      cleanupTransientDatasetDrill();
      els.shotAnalysisDialog.close();
      try { globalThis.NativeApp?.exitShotAnalysisLandscape?.(); } catch (_) {}
    }
    if (closeError) toast(`Capture closed with an error: ${closeError.message}`);
  }

  async function startNewShotAnalysisSession() {
    if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) await stopShotAnalysisRecording();
    if (shotAnalysisInterruptedRecordingPromise) await shotAnalysisInterruptedRecordingPromise;
    await persistShotAnalysisSession("new-session");
    discardUnretainedNativeMedia();
    newShotAnalysisSession();
    analysisLog("camera-available", { active:shotAnalysisCameraOn(), settings:cameraSettingsForAnalysis() });
  }

  async function togglePlaybackFromShotAnalysis() {
    if (calibrationFeedRunning) await stopGuidedFeed();
    else if (playbackRunning || calibrationTestRunning || robotIsActive()) await stopPlayback();
    else await startPlayback();
    renderShotAnalysisControls();
  }

  function downloadShotDatasetFiles() {
    if (!shotAnalysisSession) return;
    if (typeof globalThis.NativeApp?.exportDatasetZip === "function") {
      const media = [];
      const seen = new Set();
      (shotAnalysisSession.clips || []).forEach((clip, index) => {
        const base = String(clip.id || `${shotAnalysisSession.id}-clip-${index + 1}`).replace(/[^A-Za-z0-9._-]/g, "_");
        if (clip.video?.sourceName && !seen.has(clip.video.sourceName)) {
          seen.add(clip.video.sourceName);
          media.push({ sourceName:clip.video.sourceName, archiveName:`clips/${base}.mp4` });
        }
        if (clip.audio?.wavSourceName && !seen.has(clip.audio.wavSourceName)) {
          seen.add(clip.audio.wavSourceName);
          media.push({ sourceName:clip.audio.wavSourceName, archiveName:`clips/${base}.wav` });
        }
        if (clip.audio?.metadataSourceName && !seen.has(clip.audio.metadataSourceName)) {
          seen.add(clip.audio.metadataSourceName);
          media.push({ sourceName:clip.audio.metadataSourceName, archiveName:`clips/${base}-audio.json` });
        }
      });
      if (shotAnalysisNativeVideoName && shotAnalysisNativeVideoBytes > 0 && !seen.has(shotAnalysisNativeVideoName)) {
        const extension = shotAnalysisNativeVideoMimeType.includes("mp4") ? "mp4" : "webm";
        media.push({ sourceName:shotAnalysisNativeVideoName, archiveName:`${shotAnalysisSession.id}.${extension}` });
      }
      shotAnalysisImages.forEach((image, index) => {
        if (!image.nativeMediaName) return;
        const extension = image.mimeType?.includes("png") ? "png" : "jpg";
        media.push({ sourceName:image.nativeMediaName, archiveName:`${shotAnalysisSession.id}-${String(index + 1).padStart(2,"0")}-${image.kind}.${extension}` });
      });
      globalThis.NativeApp.exportDatasetZip(`${shotAnalysisSession.id}.zip`, JSON.stringify(shotAnalysisLogObject(), null, 2), JSON.stringify(media));
      return;
    }
    downloadShotAnalysisLog();
    if (shotAnalysisVideoAvailable()) downloadShotAnalysisVideo();
    shotAnalysisImages.forEach((image, index) => {
      const extension = image.mimeType?.includes("png") ? "png" : "jpg";
      downloadBlobFile(`${shotAnalysisSession.id}-${String(index + 1).padStart(2,"0")}-${image.kind}.${extension}`, image.blob);
    });
  }

  async function startSingleBallCapture() {
    if (shotSingleCaptureRunning || shotDatasetCaptureRunning || shotDatasetCaptureStarting) return;
    if (!robot) {
      els.shotSingleStatus.textContent = "Robot controller is unavailable in this build.";
      return;
    }
    if (!robot.connected || !robot.authenticated) {
      els.shotSingleStatus.textContent = "Connect and authenticate Nova; capture will start after it is ready.";
      requestRobotConnection("Single-ball camera pilot", () => { void startSingleBallCapture(); });
      return;
    }
    const presetKey = Object.prototype.hasOwnProperty.call(DEFAULT_SHOT_PRESETS, els.shotSinglePreset.value)
      ? els.shotSinglePreset.value : "noSpinCenter";
    const preset = DEFAULT_SHOT_PRESETS[presetKey];
    const exposureUs = Math.round(clamp(els.shotTrackingExposure.value, 500, 2000, 1000));
    developerSettings.trackingExposureUs = exposureUs;
    saveDeveloperSettings();
    shotSingleCaptureRunning = true;
    renderShotAnalysisControls();
    let captureEntry = null;
    try {
      await startShotAnalysisCamera();
      if (developerSettings.captureAudio && !shotAnalysisNativeAudioEnabled) {
        throw new Error("Raw bounce audio is enabled but microphone permission or input is unavailable.");
      }
      const session = ensureShotAnalysisSession();
      session.clips ||= [];
      session.singleBallCaptures ||= [];
      const captureId = `${session.id}-single-${String(session.singleBallCaptures.length + 1).padStart(3, "0")}`;
      captureEntry = {
        captureId,
        presetKey,
        label:preset.label,
        params:safeAnalysisValue(preset.params),
        exposureTimeUsRequested:exposureUs,
        status:"preparing",
        startedAt:new Date().toISOString(),
        preRollSeconds:.75,
        postRollSeconds:1.25,
      };
      session.singleBallCaptures.push(captureEntry);
      els.shotSingleStatus.textContent = `Starting ${exposureUs} µs exposure capture…`;
      await startShotAnalysisRecording(captureId);
      captureEntry.status = "recording";
      analysisLog("single-ball-capture-start", captureEntry);
      await new Promise(resolve => setTimeout(resolve, 750));
      shotAnalysisExpectedShot = analysisShotSnapshot({ label:preset.label, nodeType:"shot", params:preset.params, baseParams:preset.params });
      els.shotSingleStatus.textContent = `Recording · firing ${preset.label.toLowerCase()}…`;
      let shotCompleted = false;
      await runCalibrationTestShot(preset.params, `${preset.label} camera pilot`, () => { shotCompleted = true; });
      captureEntry.shotCompleted = shotCompleted;
      await new Promise(resolve => setTimeout(resolve, shotCompleted ? 1250 : 300));
      if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) await stopShotAnalysisRecording();
      captureEntry.status = shotCompleted ? "complete" : "shot-not-confirmed";
      captureEntry.finishedAt = new Date().toISOString();
      await persistShotAnalysisSession("single-ball-capture");
      els.shotSingleStatus.textContent = shotCompleted
        ? `${preset.label} saved with video, raw WAV and synchronized diagnostics.`
        : "The clip was saved, but Nova did not confirm a completed ball. Review the log before using it.";
    } catch (error) {
      if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) {
        try { await stopShotAnalysisRecording(); } catch (_) {}
      }
      if (captureEntry) {
        captureEntry.status = "error";
        captureEntry.error = error.message;
        captureEntry.finishedAt = new Date().toISOString();
      }
      analysisLog("single-ball-capture-error", { message:error.message });
      els.shotSingleStatus.textContent = `Single-ball capture failed: ${error.message}`;
      toast(error.message);
    } finally {
      shotAnalysisExpectedShot = null;
      shotSingleCaptureRunning = false;
      renderShotAnalysisControls();
    }
  }

  async function startShotDatasetCapture() {
    if (shotDatasetCaptureStarting && !shotDatasetCaptureRunning) return;
    if (shotDatasetCaptureRunning) {
      if (pendingRobotReason === "Record dataset") clearPendingRobotAction();
      shotDatasetRequestedFinishReason = "user-stop";
      await stopPlayback();
      await shotDatasetFinalizeAction?.(shotDatasetRequestedFinishReason);
      if (shotDatasetFinalizePromise) await shotDatasetFinalizePromise;
      return;
    }
    shotDatasetCaptureStarting = true;
    renderShotDatasetControls();
    let previousTuning = null;
    try {
      const landmarkCount = developerSettings.calibration?.landmarks?.length || 0;
      await startShotAnalysisCamera();
      if (developerSettings.captureAudio) {
        const hasAudio = shotAnalysisNativeCameraActive ? shotAnalysisNativeAudioEnabled : Boolean(shotAnalysisStream?.getAudioTracks?.().length);
        if (!hasAudio) throw new Error("Microphone audio is required while Capture microphone audio is enabled. Grant microphone permission or turn that option off.");
      }

      const automationConfig = shotDatasetAutomationConfig;
      const config = automationConfig || shotDatasetConfigFromInputs();
      developerSettings.datasetRepetitions = config.repetitions;
      developerSettings.datasetIntervalSeconds = config.intervalSeconds;
      saveDeveloperSettings();
      const { drill, manifest } = buildDatasetProtocolDrill(config.repetitions, config.intervalSeconds, config.conditions);
      const captureSeconds = 2.5 + Math.max(0, manifest.sampleCount - 1) * manifest.intervalSeconds;
      const expectedCaptureBytes = Math.ceil((captureSeconds + 30) * 1_600_000 + 128 * 1024 * 1024);
      const nativeStorage = nativeJson("getNativeCaptureStorage");
      if (Number.isFinite(nativeStorage?.availableBytes) && nativeStorage.availableBytes < expectedCaptureBytes) {
        throw new Error(`Not enough free app storage for this dataset. About ${formatBytes(expectedCaptureBytes)} is needed; ${formatBytes(nativeStorage.availableBytes)} is available. Clear developer artifacts or free phone storage.`);
      }
      await startNewShotAnalysisSession();
      const session = ensureShotAnalysisSession();
      session.dataset = {
        ...manifest,
        automation:safeAnalysisValue(automationConfig),
        status:"prepared",
        calibrationLandmarkCount:landmarkCount,
        calibrationComplete:landmarkCount >= 6,
        completedSamples:0,
        preRollSeconds:1.5,
        postRollSeconds:1,
        estimatedCaptureBytes:expectedCaptureBytes,
        availableCaptureBytesAtStart:nativeStorage?.availableBytes ?? null,
        liveTuning:{ ...DrillAdjustments.DEFAULT_TUNING },
      };
      session.drill = { id:drill.id, name:drill.name, source:"user" };
      session.drillDefinition = safeAnalysisValue(drill);
      analysisLog("dataset-prepared", session.dataset);
      els.shotDatasetStatus.textContent = landmarkCount >= 6
        ? "Dataset prepared. Recording starts now; complete any Nova safety prompts while the robot becomes ready."
        : "Dataset prepared without full table calibration. Recording starts now; add landmarks later to improve trajectory alignment.";
      renderShotAnalysisControls();

      previousTuning = { ...liveTuning };
      // Capture the complete interaction from the user's button press. This
      // includes robot connection/safety latency before the first ball, rather
      // than starting only once Nova reports Ready.
      shotDatasetCaptureRunning = true;
      shotDatasetCaptureStarting = false;
      shotDatasetRequestedFinishReason = "";
      shotDatasetFinalizePromise = new Promise(resolve => { resolveShotDatasetFinalize = resolve; });
      let finalizingPromise = null;
      shotDatasetFinalizeAction = (reason = "playback-finished") => {
        if (finalizingPromise) return finalizingPromise;
        finalizingPromise = (async () => {
          const captureErrors = [];
          try {
            analysisLog("dataset-playback-ended", { completedSamples:shotDatasetDelivered, expectedSamples:manifest.sampleCount, reason });
            if (reason === "playback-finished") await new Promise(resolve => setTimeout(resolve, 1000));
            if (shotAnalysisCameraOn()) {
              const postImage = await captureShotAnalysisImage("post-sequence");
              if (!postImage) captureErrors.push("post-sequence image could not be captured");
            }
            if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) {
              try { await stopShotAnalysisRecording(); }
              catch (error) {
                captureErrors.push(`video finalization failed: ${error.message}`);
                analysisLog("dataset-recording-finalize-error", { message:error.message });
              }
            }
            if (shotAnalysisInterruptedRecordingPromise) await shotAnalysisInterruptedRecordingPromise;
            session.dataset.completedSamples = shotDatasetDelivered;
            if (!shotAnalysisVideoAvailable()) captureErrors.push("recorded video is missing or empty");
            session.dataset.captureErrors = captureErrors;
            session.dataset.status = captureErrors.length
              ? "capture-error"
              : reason === "playback-finished" && shotDatasetDelivered >= manifest.sampleCount ? "complete" : "stopped-early";
            session.dataset.finishReason = reason;
            session.dataset.finishedAt = new Date().toISOString();
            await persistShotAnalysisSession("dataset-finished");
            els.shotDatasetStatus.textContent = session.dataset.status === "complete"
              ? `Complete · ${shotDatasetDelivered} served-ball events captured. Download the dataset files.`
              : session.dataset.status === "capture-error"
                ? `Capture needs attention · ${captureErrors.join("; ")}. The log and any completed media can still be downloaded.`
              : `Stopped early · ${shotDatasetDelivered} / ${manifest.sampleCount} served-ball events captured.`;
          } finally {
            if (previousTuning) {
              liveTuning = previousTuning;
              liveTuningRevision += 1;
              saveLiveTuningPreference();
            }
            shotDatasetCaptureRunning = false;
            shotDatasetRequestedFinishReason = "";
            shotAnalysisExpectedShot = null;
            resolveShotDatasetFinalize?.();
            resolveShotDatasetFinalize = null;
            shotDatasetFinalizePromise = null;
            shotDatasetFinalizeAction = null;
            shotDatasetAutomationConfig = null;
            cleanupTransientDatasetDrill();
            renderShotAnalysisControls();
          }
        })();
        return finalizingPromise;
      };
      shotDatasetDelivered = 0;
      session.dataset.status = "recording";
      session.dataset.startedAt = new Date().toISOString();
      await startShotAnalysisRecording();
      if (!shotDatasetCaptureRunning) {
        if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) await stopShotAnalysisRecording();
        return;
      }
      const preImage = await captureShotAnalysisImage("pre-sequence");
      if (!preImage) analysisLog("dataset-warning", { message:"Pre-sequence image could not be captured; video recording continues." });
      analysisLog("dataset-recording-start", { sampleCount:manifest.sampleCount, trigger:"dataset-button", preRollSeconds:1.5 });
      renderShotAnalysisControls();
      await startPlayback({
        finiteSets:1,
        purpose:"balanced-dataset",
        automation:Boolean(automationConfig),
        onReady:async () => {
          liveTuning = { ...DrillAdjustments.DEFAULT_TUNING };
          liveTuningRevision += 1;
          renderShotAnalysisControls();
          await new Promise(resolve => setTimeout(resolve, 1500));
        },
        onFinished:async () => {
          if (shotDatasetCaptureRunning) await shotDatasetFinalizeAction?.(shotDatasetRequestedFinishReason || "playback-finished");
        },
      });
      if (shotDatasetCaptureRunning && !playbackRunning && pendingRobotReason !== "Record dataset" && !els.confirmDialog.open) {
        await shotDatasetFinalizeAction?.("playback-did-not-start");
      }
    } catch (error) {
      if (shotDatasetFinalizeAction) await shotDatasetFinalizeAction("start-error");
      else {
        if (shotAnalysisRecordingActive() || shotAnalysisRecordingTransitionPromise) await stopShotAnalysisRecording();
        if (previousTuning) {
          liveTuning = previousTuning;
          liveTuningRevision += 1;
          saveLiveTuningPreference();
        }
        shotDatasetCaptureRunning = false;
        resolveShotDatasetFinalize?.();
        resolveShotDatasetFinalize = null;
        shotDatasetFinalizePromise = null;
        shotDatasetAutomationConfig = null;
        cleanupTransientDatasetDrill();
      }
      els.shotDatasetStatus.textContent = `Dataset capture could not start: ${error.message}`;
      analysisLog("dataset-error", { message:error.message });
      toast(error.message);
      renderShotAnalysisControls();
    } finally {
      shotDatasetCaptureStarting = false;
      renderShotDatasetControls();
    }
  }

  function commit({ render = true, message = null } = {}) {
    saveLibrary();
    if (render) renderAll();
    if (message) toast(message);
  }

  function currentSettingsToHeader() {
    // Run has no separate session timing control. Timing belongs to the
    // authored drill graph and continuous playback reuses that plan.
  }

  function appViewLabel(view) {
    return view === "run" ? "Run drill" : view === "editor" ? "Drill editor" : view === "robot" ? "Robot" : view === "developer" ? "Development" : "Drill library";
  }

  function getAiContext() {
    const calibrationOpen = Boolean(els.calibrationDialog?.open);
    const poseOpen = Boolean(els.poseCalibrationDialog?.open);
    const addNodeOpen = Boolean(els.addNodeDialog?.open);
    const modalOpen = calibrationOpen || poseOpen || addNodeOpen;
    const screen = calibrationOpen ? "Calibration" : poseOpen ? "Robot placement" : addNodeOpen ? "Add drill node" : appViewLabel(appView);
    const drillVisible = !calibrationOpen && !poseOpen && (appView === "run" || appView === "editor");
    const drill = drillVisible ? activeDrill() : null;
    const context = {
      screen,
      activeDrill: drill ? (isActiveBuiltIn() ? builtInDisplayName(drill.name) : drill.name) : null,
      drillSource: drill ? (isActiveBuiltIn() ? "Built-in" : "My drills") : null,
      selection: null,
      localContext: [],
      robotStatus: robot?.connected ? robotPhaseLabel(robot.snapshot()) : "Disconnected",
      activity: playbackRunning ? "Running drill" : calibrationFeedRunning ? "Calibration feed" : calibrationTestRunning ? "Calibration test" : "Idle",
    };
    if (!calibrationOpen && appView === "library") {
      const path = folderPath(libraryView.root, libraryView.folderId).map(item => item.name).join(" / ");
      context.localContext.push(`Browsing: ${libraryView.root === "builtin" ? "Built-in drills" : "My drills"}`);
      context.localContext.push(`Folder: ${path}`);
      context.localContext.push(libraryView.query ? `Search filter: ${libraryView.query}` : "Search filter: none");
    } else if (!modalOpen && appView === "robot") {
      context.localContext.push(`Idle STOP: ${library.robotSettings.stopAfterNoShotMinutes ? `${library.robotSettings.stopAfterNoShotMinutes} minutes after the last shot` : "Never"}`);
      context.localContext.push(`BLE disconnect: ${library.robotSettings.disconnectAfterIdleMinutes ? `${library.robotSettings.disconnectAfterIdleMinutes} minutes unused` : "Never"}`);
      context.localContext.push(`Adaptive timing player: ${activePlayerModel().name} at ${fmt(activePlayerModel().timingSpeedPct,0)}%`);
    } else if (!modalOpen && appView === "developer") {
      context.localContext.push(`Development mode: ${developerSettings.enabled ? "enabled" : "disabled"}`);
      context.localContext.push("Temporary tools: camera alignment and balanced dataset capture");
    } else if (!calibrationOpen && appView === "run" && drill) {
      context.localContext.push("Playback: continuous loops until stopped");
      context.localContext.push("Timing: authored by drill graph connections");
    } else if (!calibrationOpen && appView === "editor") {
      context.localContext.push(`Editor controls: ${shotEditorMode === "manual" ? "Manual launch parameters" : "Intuitive placement"}`);
    } else if (calibrationOpen) {
      const section = els.calibrationPoseTab?.classList.contains("active") ? "Robot pose" : els.calibrationTableTab?.classList.contains("active") ? "Table and trajectory" : "Guided launch calibration";
      context.localContext.push(`Open section: ${section}`);
    } else if (poseOpen) {
      context.localContext.push("Open tool: Robot placement");
    } else if (addNodeOpen) {
      context.localContext.push(`Open tool: ${els.addNodeDialogTitle?.textContent || "Add to drill"}`);
    }
    if (!calibrationOpen && !poseOpen && drill && appView === "editor" && selection?.kind === "node") {
      const node = getNode(drill, selection.id);
      if (node) context.selection = `${node.type}: ${node.label}`;
    } else if (!calibrationOpen && !poseOpen && appView === "editor" && selection?.kind === "edge") {
      context.selection = "shot transition";
      context.localContext.push("Editing the delay between two drill nodes");
    }
    return context;
  }

  function getAiActionCatalog() {
    return {
      screens: ["library", "run", "editor", "robot", "developer", "calibration"],
      builtIns: (builtInCatalog?.drills || []).map(drill => ({
        id: drill.id,
        name: builtInDisplayName(drill.name),
        folder: BUILT_IN_FOLDER_DEFS.find(folder => folder.id === drill.libraryFolderId)?.name || "Built-in drills",
      })),
    };
  }

  function performAiAction(action) {
    if (action?.action === "open_builtin_drill") {
      const drill = builtInCatalog.drills.find(item => item.id === String(action.builtInDrillId));
      if (!drill) throw new Error("That built-in drill is not available.");
      selectLibraryDrill("builtin", drill, "run");
      return `Opened ${builtInDisplayName(drill.name)}`;
    }
    if (action?.action === "open_screen") {
      if (action.screen === "calibration") openCalibrationWorkspace("guided");
      else navigateApp(action.screen, { push: true });
      return `Opened ${action.screen}`;
    }
    throw new Error("Unsupported UI action.");
  }

  function navigateApp(view, { push = true, allowBuiltInEditor = false } = {}) {
    const normalized = ["library", "run", "editor", "robot", "developer"].includes(view) ? view : "library";
    if (normalized === "editor" && isActiveBuiltIn() && !allowBuiltInEditor) {
      const drill = activeDrill();
      askConfirm(
        "Copy this drill to edit it?",
        `“${builtInDisplayName(drill?.name || "Built-in drill")}” is part of the read-only library. Create your own copy and open it in the editor?`,
        () => { copyActiveBuiltInToMyDrills(); navigateApp("editor", { push: true, allowBuiltInEditor: true }); },
        { actionLabel: "Copy & edit", actionClass: "primary" }
      );
      return;
    }
    if (normalized === "run" && !activeDrill()) view = "library";
    if (normalized === "editor" && !activeDrill()) view = "library";
    const next = ["library", "run", "editor", "robot", "developer"].includes(view) ? view : "library";
    if (appView === "run" && next !== "run" && (playbackRunning || calibrationTestRunning || robotIsActive())) {
      void enterRobotIdleState("Leaving Run");
    }
    if (push && next !== appView) appHistory.push(appView);
    appView = next;
    inspectorOpen = false;
    selection = next === "editor" ? selection : selection;
    document.body.dataset.appView = next;
    const screens = { library: els.libraryScreen, run: els.runScreen, editor: els.editorScreen, robot: els.robotScreen, developer: els.developerScreen };
    Object.entries(screens).forEach(([key, screen]) => { if (screen) screen.hidden = key !== next; });
    if (els.topbarContext) els.topbarContext.textContent = appViewLabel(next);
    if (els.topBackBtn) els.topBackBtn.hidden = appHistory.length === 0;
    document.body.classList.remove("details-open");
    if (next === "editor") setTimeout(() => { renderGraph(); fitGraph(); }, 20);
    renderRunPage();
    renderRobotSetupSummary();
    if (next === "robot") renderRecordingStorage();
  }

  function syncVisualViewportHeight() {
    const height = Math.max(320, Math.round(window.visualViewport?.height || window.innerHeight));
    document.documentElement.style.setProperty("--app-viewport-height", `${height}px`);
  }

  function goBackApp() {
    inspectorOpen = false;
    document.body.classList.remove("details-open");
    const previous = appHistory.pop();
    if (previous) navigateApp(previous, { push: false });
    else navigateApp("library", { push: false });
  }

  function openInspectorScreen() {
    inspectorOpen = Boolean(selection);
    if (selection?.kind === "node" && isBallNode(getNode(activeDrill(), selection.id))) {
      shotEditorMode = "intuitive";
      renderInspector();
    }
    document.body.classList.toggle("details-open", inspectorOpen);
  }

  function closeInspectorScreen() {
    inspectorOpen = false;
    selection = null;
    document.body.classList.remove("details-open");
    renderInspector();
    renderGraph();
  }

  function renderInspectorWithoutJumping() {
    const scrollTop = els.inspectorContent.scrollTop;
    renderInspector();
    els.inspectorContent.scrollTop = scrollTop;
  }

  function activeDrillDescription(drill = activeDrill()) {
    if (!drill) return "Select a drill from the library to start a session.";
    if (drill.description) return drill.description;
    const tags = Array.isArray(drill.tags) && drill.tags.length ? ` · ${drill.tags.join(" · ")}` : "";
    const ballCount = drill.nodes.filter(isBallNode).length;
    const serveCount = drill.nodes.filter(node => node.type === "serve").length;
    return `${ballCount} ball node${ballCount === 1 ? "" : "s"}${serveCount ? ` · ${serveCount} serve${serveCount === 1 ? "" : "s"}` : ""}${tags}`;
  }

  function drillPose(drill = activeDrill()) {
    const p = drill?.robotPose || library?.calibration?.pose || {};
    return PoseCalibration.sanitizePose(p);
  }
  function currentRobotPose() {
    return PoseCalibration.sanitizePose(library?.calibration?.pose || {});
  }
  function poseDifference(reference, current = currentRobotPose()) {
    return {
      distanceM: Math.hypot(current.x - reference.x, current.y - reference.y, current.z - finite(reference.z, 0)),
      yawDeg: Math.abs(current.yawDeg - reference.yawDeg),
      tiltDeg: Math.hypot(current.pitchDeg - finite(reference.pitchDeg, 0), current.rollDeg - finite(reference.rollDeg, 0)),
    };
  }
  function poseNeedsCompensation(reference, current = currentRobotPose()) {
    const difference = poseDifference(reference, current);
    return difference.distanceM > .001 || difference.yawDeg > .05 || difference.tiltDeg > .05;
  }
  function robotSetupMiniSvg(currentPose = currentRobotPose()) {
    const table = library?.calibration?.table || regulationTable();
    const w = 250, h = 118, pad = 12;
    const sx = (w - pad * 2) / table.length;
    const sy = (h - pad * 2) / table.width;
    const ray = 28;
    const marker = (pose, color) => {
      const x = pad + pose.x * sx;
      const y = h / 2 - pose.y * sy;
      const a = radians(pose.yawDeg);
      return `<circle cx="${x}" cy="${y}" r="7" fill="${color}"/><line x1="${x}" y1="${y}" x2="${x+Math.cos(a)*ray}" y2="${y-Math.sin(a)*ray}" stroke="${color}" stroke-width="3"/>`;
    };
    return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Saved robot position"><rect x="${pad}" y="${pad}" width="${w-pad*2}" height="${h-pad*2}" rx="4" fill="#123047" stroke="#6f8196"/><line x1="${w/2}" x2="${w/2}" y1="${pad}" y2="${h-pad}" stroke="#d7e0e9"/>${marker(currentPose,"#55c98c")}</svg>`;
  }

  function renderRobotSetupSummary() {
    if (!els.runRobotSetup) return;
    const drill = activeDrill();
    if (!drill) { els.runRobotSetup.innerHTML = `<p class="helper">Choose a drill first.</p>`; return; }
    const current = currentRobotPose();
    const session = library.calibration.poseSession;
    const stale = PoseCalibration.isStale(session);
    els.runRobotSetup.innerHTML = `<div class="robot-setup-mini">${robotSetupMiniSvg(current)}</div>`;
    if (els.runPoseStatus) {
      const uncertainty = session?.uncertainty || PoseCalibration.DEFAULT_UNCERTAINTY;
      els.runPoseStatus.textContent = stale
        ? `Position check recommended · last verified ${session?.verifiedAt ? `${Math.floor(PoseCalibration.ageDays(session.verifiedAt))} days ago` : "never"}`
        : session?.verifiedAt
          ? `Position verified · estimated uncertainty ±${fmt(uncertainty.xCm,1)} cm / ±${fmt(uncertainty.yCm,1)} cm / ±${fmt(uncertainty.yawDeg,1)}°`
          : `Position saved recently but not verified · estimated uncertainty ±${fmt(uncertainty.xCm,1)} cm / ±${fmt(uncertainty.yCm,1)} cm / ±${fmt(uncertainty.yawDeg,1)}°`;
      els.runPoseStatus.classList.toggle("active", stale);
    }
  }

  function renderRunPage() {
    const drill = activeDrill();
    if (els.runDrillTitle) els.runDrillTitle.textContent = drill ? (isActiveBuiltIn() ? builtInDisplayName(drill.name) : drill.name) : "Choose a drill";
    if (els.runDrillDescription) els.runDrillDescription.textContent = activeDrillDescription(drill);
    renderRunTrainingCard(drill);
    renderRobotSetupSummary();
    renderRunPreview();
    renderDrillRecording();
  }

  function renderRunTrainingCard(drill = activeDrill()) {
    const stage = drill?.training;
    els.runTrainingCard.hidden = !stage;
    els.runTrainingCard.replaceChildren();
    if (!stage) return;
    const path = TRAINING_PATHS.find(candidate => candidate.id === stage.pathId);
    const stages = trainingStages(stage.pathId);
    const complete = stageIsComplete(drill);
    const next = stages.find(candidate => candidate.training.stageNumber === stage.stageNumber + 1);
    els.runTrainingCard.innerHTML = `<div class="run-training-heading"><span>${escapeHtml(path?.name || "Training")} · Step ${stage.stageNumber} of ${stages.length}</span><strong>${escapeHtml(stage.title)}</strong></div><div class="run-training-guidance"><div><span>Focus</span><p>${escapeHtml(stage.focus)}</p></div><div><span>Complete when</span><p>${escapeHtml(stage.target)}</p></div></div><p class="run-training-status">${complete ? "Step completed. Practise again or continue when ready." : "After practising, record whether this step is ready to progress."}</p><div class="run-training-actions"><button type="button" class="button ghost" data-training-result="repeat">Not yet</button><button type="button" class="button primary" data-training-result="complete">${complete ? "Completed ✓" : "Complete step"}</button>${complete && next ? `<button type="button" class="button primary wide" data-training-next="1">Next step ›</button>` : ""}</div>`;
    els.runTrainingCard.querySelector('[data-training-result="repeat"]')?.addEventListener("click", () => {
      setTrainingStageComplete(drill, false);
      renderRunTrainingCard(drill);
      toast("Kept this step as the next one to practise.");
    });
    els.runTrainingCard.querySelector('[data-training-result="complete"]')?.addEventListener("click", () => {
      setTrainingStageComplete(drill, true);
      renderRunTrainingCard(drill);
      toast(next ? "Step completed. The next step is ready." : `${path?.name || "Training path"} completed.`);
    });
    els.runTrainingCard.querySelector('[data-training-next="1"]')?.addEventListener("click", () => startTrainingStage(next));
  }

  const RUN_PREVIEW_SAMPLES = 12;
  const SHOT_VARIATION_SOLVER_OPTIONS = Object.freeze({
    attempts: 12, maxEvaluations: 100, maxIterations: 7,
    landingToleranceM: .006, clearanceToleranceM: .004,
  });
  const RUN_PREVIEW_COLORS = ["#62a8ff", "#ff79c6", "#ffd166", "#55c98c", "#b58cff", "#ff9466", "#65d6ce"];

  function previewWeightedChoice(edges, random) {
    const total = edges.reduce((sum, edge) => sum + Math.max(0, edge.weight), 0);
    if (!(total > 0)) return edges[0] || null;
    let value = random() * total;
    for (const edge of edges) {
      value -= Math.max(0, edge.weight);
      if (value <= 0) return edge;
    }
    return edges.at(-1) || null;
  }

  function compileRunPreviewInvocation(drillId, random, output, stack = []) {
    if (stack.includes(drillId) || output.length >= 80) return;
    const drill = getDrill(drillId);
    if (!drill) return;
    let node = getNode(drill, drill.startNodeId);
    const repeaters = new Map(drill.nodes.filter(candidate => candidate.type === "counter")
      .map(candidate => [candidate.id, candidate.startCount]));
    let transitions = 0;
    while (node && transitions++ < MAX_TRANSITIONS && output.length < 80) {
      for (const repeater of drill.nodes.filter(candidate => candidate.type === "counter" && candidate.clearOnNodeIds.includes(node.id))) {
        repeaters.set(repeater.id, repeater.startCount);
      }
      let edge = null;
      if (isBallNode(node)) {
        output.push({ drillId, nodeId: node.id, nodeType: node.type, label: node.label, params: node.params, variation: node.variation });
        edge = outgoing(drill, node.id)[0] || null;
      } else if (node.type === "random") {
        edge = previewWeightedChoice(outgoing(drill, node.id), random);
      } else if (node.type === "drill") {
        compileRunPreviewInvocation(node.referencedDrillId, random, output, [...stack, drillId]);
        edge = outgoing(drill, node.id)[0] || null;
      } else if (node.type === "counter") {
        const remaining = repeaters.get(node.id) ?? node.startCount;
        if (remaining > 0) {
          repeaters.set(node.id, remaining - 1);
          edge = edgeForSlot(drill, node.id, "A");
        } else {
          repeaters.set(node.id, node.startCount);
          edge = edgeForSlot(drill, node.id, "B");
        }
      }
      if (!edge) break;
      node = getNode(drill, edge.target);
    }
  }

  function sampleRunPreviewShot(source, random) {
    const adjusted = adjustedShotForRuntime(source.params, source.drillId, source.nodeType);
    let params = adjusted.params;
    let prediction = adjusted.prediction;
    if (source.variation?.enabled) {
      const shifted = variationShiftedToEffectiveShot(source.variation, source.params, adjusted);
      const entry = variationCacheEntry({ ...source, variation: shifted }, adjusted.params, true);
      const sampled = entry?.prepared?.ok ? ShotVariation.sample(entry.prepared, entry.evaluate, random, SHOT_VARIATION_SOLVER_OPTIONS) : null;
      if (!sampled) return null;
      params = sampled.params;
      prediction = sampled.prediction;
    }
    prediction = prediction || predictTrajectory(params, calibrationAtPose(currentRobotPose()), { serve: source.nodeType === "serve" });
    const landing = source.nodeType === "serve" ? prediction.secondBounce : prediction.landing;
    return landing ? { ...source, params, prediction, landing } : null;
  }

  function runPreviewSignature() {
    const drill = activeDrill();
    return drill ? JSON.stringify([drill.id, drill.nodes, drill.edges, liveTuning, currentRobotPose(), library.calibration.nova, library.calibration.physics]) : "none";
  }

  function buildRunPreview() {
    const positions = [];
    for (let repetition = 0; repetition < RUN_PREVIEW_SAMPLES; repetition += 1) {
      const random = ShotVariation.createRng(0x5eed1234 + repetition * 0x9e3779b9);
      const sequence = [];
      compileRunPreviewInvocation(activeDrill().id, random, sequence);
      sequence.forEach((source, index) => {
        const group = positions[index] ||= [];
        const sample = sampleRunPreviewShot(source, random);
        if (sample) group.push(sample);
      });
    }
    return positions;
  }

  function runPreviewTableSvg(positions, page) {
    const table = library.calibration.table;
    const colors = RUN_PREVIEW_COLORS;
    const { left, netY, width, receiverHeight, height } = LANDING_VIEW;
    const sx = lateralM => left + (lateralM + table.width / 2) / table.width * width;
    const sy = longitudinalM => netY + clamp((longitudinalM - table.length / 2) / (table.length / 2), 0, 1, 0) * receiverHeight;
    const shown = page === 0 ? positions : [positions[page - 1] || []];
    const pointMarkup = shown.map((samples, shownIndex) => {
      const ballIndex = page === 0 ? shownIndex : page - 1;
      const color = colors[ballIndex % colors.length];
      return samples.map(sample => {
        const x = sx(sample.landing.y);
        const y = sy(sample.landing.x);
        const opacity = page === 0 ? .68 : .45;
        return `<g><circle cx="${fmt(x,2)}" cy="${fmt(y,2)}" r="${page === 0 ? 9 : 7}" fill="${color}" fill-opacity="${opacity}" stroke="${color}" stroke-width="1.5"/><text x="${fmt(x,2)}" y="${fmt(y + 3.2,2)}" text-anchor="middle" fill="#08111b" font-size="${page === 0 ? 9 : 8}" font-weight="900">${ballIndex + 1}</text></g>`;
      }).join("");
    }).join("");
    return `<svg class="run-preview-table intuitive-landing-table" viewBox="0 0 360 ${height}" role="img" aria-label="Sampled receiver-side landing positions">
      <rect x="${left}" y="0" width="${width}" height="${netY}" class="landing-table-surface landing-robot-strip"/>
      <rect x="${left}" y="${netY}" width="${width}" height="${receiverHeight}" rx="3" class="landing-table-surface landing-receiver-half"/>
      <line x1="${left}" y1="0" x2="${left}" y2="${netY + receiverHeight}" class="landing-table-edge"/>
      <line x1="${left + width}" y1="0" x2="${left + width}" y2="${netY + receiverHeight}" class="landing-table-edge"/>
      <line x1="${left}" y1="${netY + receiverHeight}" x2="${left + width}" y2="${netY + receiverHeight}" class="landing-table-edge"/>
      <text x="180" y="12" class="landing-side-label">ROBOT SIDE</text>
      <line x1="${left - 5}" y1="${netY}" x2="${left + width + 5}" y2="${netY}" class="landing-net"/>
      <text x="180" y="${netY - 5}" class="landing-net-label">NET</text>
      <line x1="180" y1="0" x2="180" y2="${netY + receiverHeight}" class="landing-centre-line"/>
      ${pointMarkup}
      <text x="180" y="${height - 4}" class="landing-side-label">RECEIVER END</text>
    </svg>`;
  }

  function runPreviewSpinHtml(samples) {
    const spins = samples.map(sample => sample.params.spinRps).filter(Number.isFinite);
    const average = spins.reduce((sum, value) => sum + value, 0) / Math.max(1, spins.length);
    const magnitude = Math.abs(average);
    const strength = magnitude < 1 ? 0 : magnitude < 15 ? 1 : magnitude < 35 ? 2 : magnitude < 60 ? 3 : 4;
    const direction = average > 1 ? "Topspin" : average < -1 ? "Underspin" : "No spin";
    const label = strength === 0 ? "None" : ["", "Light", "Medium", "Strong", "Very strong"][strength];
    const range = spins.length ? `${fmt(Math.min(...spins),0)}–${fmt(Math.max(...spins),0)} rps` : "—";
    return `<div class="run-preview-spin" aria-label="${direction}, ${label.toLowerCase()}, ${range}">
      <span class="spin-visual ${average < -1 ? "reverse" : average > 1 ? "forward" : "none"}" aria-hidden="true"><i>${average < -1 ? "↺" : average > 1 ? "↻" : "•"}</i></span>
      <span><strong>${direction}</strong><small>${label} · ${range}</small></span>
      <span class="spin-strength" aria-hidden="true">${[1,2,3,4].map(level => `<i class="${level <= strength ? "active" : ""}"></i>`).join("")}</span>
    </div>`;
  }

  function renderRunPreview() {
    if (!els.runLandingPreview) return;
    const drill = activeDrill();
    if (!drill) {
      els.runLandingPreview.innerHTML = `<p class="run-preview-empty">Choose a drill to preview its landing pattern.</p>`;
      els.runPreviewPages.replaceChildren();
      return;
    }
    const signature = runPreviewSignature();
    if (!runPreviewCache || runPreviewCache.signature !== signature) {
      runPreviewCache = { signature, positions: buildRunPreview() };
    }
    const positions = runPreviewCache.positions;
    els.runPreviewPages.replaceChildren();
    runPreviewPage = Math.max(0, Math.min(runPreviewPage, positions.length));
    if (!positions.some(group => group.length)) {
      els.runLandingPreview.innerHTML = `<p class="run-preview-empty">No receiver-side landings could be modeled with these settings.</p>`;
      els.runPreviewPreviousBtn.disabled = true;
      els.runPreviewNextBtn.disabled = true;
      return;
    }
    const samples = runPreviewPage ? positions[runPreviewPage - 1] : [];
    const labels = [...new Set(samples.map(sample => sample.label))];
    const title = runPreviewPage === 0 ? "All balls" : `Ball ${runPreviewPage} of ${positions.length}`;
    const subtitle = runPreviewPage === 0
      ? `${positions.length} ball positions · ${positions.some(group => group.length < RUN_PREVIEW_SAMPLES) ? "up to " : ""}${RUN_PREVIEW_SAMPLES} samples each`
      : !labels.length ? "No modeled landing for this ball"
        : labels.length === 1 ? labels[0] : `${labels.length} possible balls at this position`;
    els.runLandingPreview.innerHTML = `<div class="run-preview-copy"><strong>${escapeHtml(title)}</strong><span>${escapeHtml(subtitle)}</span></div>
      ${runPreviewTableSvg(positions, runPreviewPage)}
      ${runPreviewPage === 0 ? `<div class="run-preview-legend">${positions.map((_, index) => `<span><i style="--preview-color:${RUN_PREVIEW_COLORS[index % RUN_PREVIEW_COLORS.length]}">${index + 1}</i>Ball ${index + 1}</span>`).join("")}</div>` : samples.length ? runPreviewSpinHtml(samples) : ""}`;
    ["All", ...positions.map((_, index) => String(index + 1))].forEach((label, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.role = "tab";
      button.textContent = label;
      button.className = index === runPreviewPage ? "active" : "";
      button.setAttribute("aria-selected", String(index === runPreviewPage));
      button.setAttribute("aria-label", index ? `Show ball ${index}` : "Show all balls");
      button.addEventListener("click", () => { runPreviewPage = index; renderRunPreview(); });
      els.runPreviewPages.appendChild(button);
    });
    els.runPreviewPreviousBtn.disabled = runPreviewPage === 0;
    els.runPreviewNextBtn.disabled = runPreviewPage === positions.length;
  }

  function scheduleRunPreviewRender() {
    if (runPreviewTimer) clearTimeout(runPreviewTimer);
    runPreviewTimer = setTimeout(() => {
      runPreviewTimer = null;
      runPreviewCache = null;
      renderRunPreview();
    }, 120);
  }

  function openDrillDetails() {
    const drill = activeDrill();
    if (!drill) return;
    const readOnly = isActiveBuiltIn();
    els.drillNameInput.value = readOnly ? builtInDisplayName(drill.name) : drill.name;
    els.drillDescriptionInput.value = drill.description || "";
    els.drillTagsInput.value = (drill.tags || []).join(", ");
    const pose = drillPose(drill);
    els.drillRobotXInput.value = pose.x;
    els.drillRobotYInput.value = pose.y;
    els.drillRobotYawInput.value = pose.yawDeg;
    [els.drillNameInput, els.drillDescriptionInput, els.drillTagsInput, els.drillRobotXInput, els.drillRobotYInput, els.drillRobotYawInput].forEach(input => { if (input) input.disabled = readOnly; });
    els.drillDetailsReadonlyNote.hidden = !readOnly;
    els.drillDetailsReadonlyNote.innerHTML = readOnly ? `<div><strong>Built-in drill</strong><span>Built-ins update with the app. Copy it to My drills to change its metadata or graph.</span></div>` : "";
    els.copyBuiltInBtn.hidden = !readOnly;
    els.moveDrillBtn.hidden = readOnly;
    els.deleteDrillBtn.hidden = readOnly;
    els.drillDetailsDialog.showModal();
  }

  function renderAll() {
    repairLibraryIfNeeded();
    renderDrillList();
    renderGraph();
    renderInspector();
    renderValidation();
    currentSettingsToHeader();
    renderLiveTuning();
    const drill = activeDrill();
    const displayName = drill ? (isActiveBuiltIn() ? builtInDisplayName(drill.name) : drill.name) : "No drill";
    els.activeDrillTitle.textContent = displayName;
    els.drillNameInput.value = displayName === "No drill" ? "" : displayName;
    els.emptyHint.hidden = Boolean(drill?.nodes.length);
    renderLibraryEditState();
    renderRunPage();
    renderRobotIdleSettings();
    renderPlayerModelSettings();
    renderDeveloperSettings();
  }

  function libraryFolderDefs(root = libraryView.root) {
    return root === "builtin" ? builtInCatalog.folders : library.folders;
  }

  function libraryRootFolderId(root = libraryView.root) {
    return root === "builtin" ? "builtin-root" : null;
  }

  function folderById(root, id) {
    if (root === "builtin") return builtInCatalog.folders.find(folder => folder.id === id) ?? null;
    return library.folders.find(folder => folder.id === id) ?? null;
  }

  function folderPath(root, folderId) {
    const rootCrumb = { id: libraryRootFolderId(root), name: root === "builtin" ? "Built-in" : "My drills" };
    if (folderId === rootCrumb.id || (root === "user" && folderId == null)) return [rootCrumb];
    const path = [];
    let cursor = folderById(root, folderId);
    const seen = new Set();
    while (cursor && !seen.has(cursor.id)) {
      seen.add(cursor.id);
      path.unshift(cursor);
      cursor = folderById(root, cursor.parentId);
    }
    return [rootCrumb, ...path];
  }

  function folderLabelForDrill(root, drill) {
    const folderId = root === "builtin" ? drill.libraryFolderId : drill.folderId;
    return folderPath(root, folderId).map(item => item.name).slice(1).join(" / ") || (root === "builtin" ? "Built-in" : "My drills");
  }

  function childFolders(root, folderId) {
    const normalized = root === "builtin" ? folderId : (folderId || null);
    return libraryFolderDefs(root)
      .filter(folder => (folder.parentId || null) === (normalized || null))
      .sort((a, b) => a.name.localeCompare(b.name));
  }

  function drillsInFolder(root, folderId) {
    if (root === "builtin") return builtInCatalog.drills.filter(drill => drill.libraryFolderId === folderId);
    return library.drills.filter(drill => !drill.customSkillId && (drill.folderId || null) === (folderId || null));
  }

  function folderItemCount(root, folder) {
    return drillsInFolder(root, folder.id).length + childFolders(root, folder.id).length;
  }

  function renderLibraryBreadcrumb() {
    els.libraryBreadcrumb.replaceChildren();
    const path = folderPath(libraryView.root, libraryView.folderId);
    path.forEach((item, index) => {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "library-crumb";
      button.textContent = item.name;
      button.disabled = index === path.length - 1;
      button.addEventListener("click", () => {
        libraryView.folderId = item.id;
        libraryView.query = "";
        els.librarySearchInput.value = "";
        renderDrillList();
      });
      els.libraryBreadcrumb.appendChild(button);
      if (index < path.length - 1) {
        const sep = document.createElement("span");
        sep.textContent = "›";
        sep.className = "library-crumb-separator";
        els.libraryBreadcrumb.appendChild(sep);
      }
    });
  }

  function selectLibraryRoot(root) {
    libraryView.section = "browser";
    libraryView.root = root === "user" ? "user" : "builtin";
    libraryView.folderId = libraryRootFolderId(libraryView.root);
    libraryView.query = "";
    els.librarySearchInput.value = "";
    renderDrillList();
    renderLibraryEditState();
  }

  function selectTrainingLibrary(pathId = libraryView.trainingPathId, stageNumber = null) {
    libraryView.section = "training";
    libraryView.trainingPathId = availableTrainingPaths().some(path => path.id === pathId) ? pathId : null;
    libraryView.trainingStageNumber = Number.isInteger(stageNumber) ? stageNumber : null;
    renderDrillList();
    renderLibraryEditState();
  }

  function openTrainingStage(drill) {
    if (!drill?.training) return;
    selectTrainingLibrary(drill.training.pathId, drill.training.stageNumber);
  }

  function startTrainingStage(drill) {
    if (!drill?.training) return;
    libraryView.section = "training";
    libraryView.trainingPathId = drill.training.pathId;
    trainingProgress = { ...trainingProgress, lastPathId: drill.training.pathId };
    saveTrainingProgress();
    selectLibraryDrill(drill.customSkillId ? "user" : "builtin", drill, "run");
  }

  function renderTrainingPanel() {
    els.trainingPanel.replaceChildren();
    const selectedPath = availableTrainingPaths().find(path => path.id === libraryView.trainingPathId);
    if (!selectedPath) {
      const intro = document.createElement("div");
      intro.className = "training-intro";
      intro.innerHTML = `<span><strong>Choose one skill</strong><span>Each path moves from a predictable feed to a more realistic pattern. Progress stays on this device.</span></span><button class="button primary compact" type="button" data-add-skill>+ Add skill</button>`;
      intro.querySelector("[data-add-skill]").addEventListener("click", () => globalThis.dispatchEvent(new CustomEvent("ttrs:skill-ai", { detail: {} })));
      els.trainingPanel.appendChild(intro);
      const list = document.createElement("div");
      list.className = "training-path-list";
      for (const path of availableTrainingPaths()) {
        const stages = trainingStages(path.id);
        const completeCount = stages.filter(stageIsComplete).length;
        const next = stages.find(stage => !stageIsComplete(stage)) || stages.at(-1);
        const card = document.createElement("div");
        card.className = "training-path-card-wrap";
        const button = document.createElement("button");
        button.type = "button";
        button.className = `training-path-card${path.userOwned ? " user-owned" : ""}`;
        button.style.setProperty("--training-accent", path.accent);
        button.innerHTML = `<span class="training-path-top"><span class="training-path-name"><strong>${escapeHtml(path.name)}</strong>${path.userOwned ? '<em>User-created</em>' : ''}</span><span>${completeCount}/${stages.length}</span></span><small>${escapeHtml(path.description)}</small><span class="training-progress-track" aria-label="${completeCount} of ${stages.length} steps completed"><i style="width:${stages.length ? completeCount / stages.length * 100 : 0}%"></i></span><span class="training-path-next">${completeCount === stages.length ? "Review path" : `Next: ${escapeHtml(next?.training.title || "Start")}`} <b>›</b></span>`;
        button.addEventListener("click", () => selectTrainingLibrary(path.id));
        card.appendChild(button);
        if (path.userOwned) {
          const deleteButton = document.createElement("button");
          deleteButton.type = "button";
          deleteButton.className = "training-path-delete";
          deleteButton.setAttribute("aria-label", `Delete ${path.name}`);
          deleteButton.title = "Delete skill";
          deleteButton.textContent = "🗑";
          deleteButton.addEventListener("click", () => askConfirm("Delete skill?", `Delete “${path.name}” and its practice drills?`, () => deleteCustomSkill(path.id)));
          card.appendChild(deleteButton);
        }
        list.appendChild(card);
      }
      els.trainingPanel.appendChild(list);
      return;
    }

    const stages = trainingStages(selectedPath.id);
    const selectedStage = stages.find(drill => drill.training.stageNumber === libraryView.trainingStageNumber);
    if (selectedStage) {
      const stage = selectedStage.training;
      const complete = stageIsComplete(selectedStage);
      const lesson = document.createElement("article");
      lesson.className = "training-lesson";
      lesson.innerHTML = `<button class="training-lesson-back" type="button" aria-label="Back to ${escapeHtml(selectedPath.name)} progression">← <span>Progression</span></button><div class="training-lesson-heading"><span>${escapeHtml(selectedPath.name)} · ${escapeHtml(trainingUnitLabel(selectedStage))}</span><h2>${escapeHtml(stage.title)}</h2><p>${escapeHtml(stage.goal)}</p></div><section class="training-lesson-section focus"><span>What to do</span><p>${escapeHtml(stage.focus)}</p></section><section class="training-lesson-section target"><span>Complete when</span><p>${escapeHtml(stage.target)}</p></section><div class="training-lesson-actions"><button class="button primary wide" type="button" data-start-training="1">${complete ? "Practise this drill again" : "Start practice"}</button><small>${complete ? "You have completed this drill. Repeating it will not reset your progress." : "After the drill, record Not yet or Complete."}</small></div>`;
      lesson.querySelector(".training-lesson-back").addEventListener("click", () => selectTrainingLibrary(selectedPath.id));
      lesson.querySelector('[data-start-training="1"]').addEventListener("click", () => startTrainingStage(selectedStage));
      els.trainingPanel.appendChild(lesson);
      return;
    }
    const completeCount = stages.filter(stageIsComplete).length;
    const head = document.createElement("div");
    head.className = "training-path-header";
    head.innerHTML = `<button class="training-back" type="button" aria-label="Back to skills">←</button><div><span>${completeCount} of ${stages.length} ${selectedPath.userOwned ? "practice drills" : "steps"} complete</span><h3>${escapeHtml(selectedPath.name)}</h3><p>${escapeHtml(selectedPath.description)}</p>${selectedPath.userOwned ? '<div class="training-owner-actions"><button class="button compact ghost" type="button" data-edit-skill>Edit with AI</button><button class="button compact danger" type="button" data-delete-skill>Delete skill</button></div>' : ''}</div>`;
    head.querySelector("button").addEventListener("click", () => selectTrainingLibrary(null));
    head.querySelector("[data-edit-skill]")?.addEventListener("click", () => globalThis.dispatchEvent(new CustomEvent("ttrs:skill-ai", { detail: { skillId: selectedPath.id } })));
    head.querySelector("[data-delete-skill]")?.addEventListener("click", () => askConfirm("Delete skill?", `Delete “${selectedPath.name}” and its practice drills?`, () => deleteCustomSkill(selectedPath.id)));
    els.trainingPanel.appendChild(head);

    const stageList = document.createElement("div");
    stageList.className = "training-stage-list";
    for (const drill of stages) {
      const stage = drill.training;
      const complete = stageIsComplete(drill);
      const card = document.createElement("article");
      card.className = `training-stage-card${complete ? " complete" : ""}`;
      card.innerHTML = `<div class="training-stage-number">${complete ? "✓" : stage.stageNumber}</div><div class="training-stage-copy"><span>${escapeHtml(trainingUnitLabel(drill))}</span><h4>${escapeHtml(stage.title)}</h4><p>${escapeHtml(stage.goal)}</p><button class="button primary wide" type="button">${complete ? "Review drill" : "View drill"}</button></div>`;
      card.querySelector("button").addEventListener("click", () => openTrainingStage(drill));
      stageList.appendChild(card);
    }
    els.trainingPanel.appendChild(stageList);
  }

  function selectLibraryDrill(source, drill, destination = "run") {
    stopPlayback();
    setActiveDrill(source, drill.id, { save: false });
    selection = null;
    commit();
    navigateApp(destination, { push: true });
    if (destination === "editor") setTimeout(fitGraph, 30);
  }

  function renderDrillList() {
    els.drillList.replaceChildren();
    const trainingOpen = libraryView.section === "training";
    const lessonOpen = trainingOpen && Number.isInteger(libraryView.trainingStageNumber);
    document.body.classList.toggle("training-lesson-open", lessonOpen);
    els.trainingLibraryTab.classList.toggle("active", trainingOpen);
    els.builtInLibraryTab.classList.toggle("active", !trainingOpen && libraryView.root === "builtin");
    els.myDrillsLibraryTab.classList.toggle("active", !trainingOpen && libraryView.root === "user");
    els.trainingLibraryTab.setAttribute("aria-selected", String(trainingOpen));
    els.builtInLibraryTab.setAttribute("aria-selected", String(!trainingOpen && libraryView.root === "builtin"));
    els.myDrillsLibraryTab.setAttribute("aria-selected", String(!trainingOpen && libraryView.root === "user"));
    els.trainingPanel.hidden = !trainingOpen;
    els.libraryBrowserPanel.hidden = trainingOpen;
    els.libraryEyebrow.textContent = trainingOpen ? "Guided practice" : "Drill library";
    els.libraryTitle.textContent = trainingOpen ? "Skills" : libraryView.root === "user" ? "My drills" : "Drills";
    els.librarySubtitle.textContent = trainingOpen ? "Build one skill at a time with guided practice." : libraryView.root === "user" ? "Create and organise your own robot drills." : "Choose a ready-made drill to run.";
    if (trainingOpen) {
      renderTrainingPanel();
      renderLibraryEditState();
      return;
    }
    renderLibraryBreadcrumb();

    const query = String(libraryView.query || "").trim().toLowerCase();
    if (!query) {
      const path = folderPath(libraryView.root, libraryView.folderId);
      if (path.length > 1) {
        const parent = path.at(-2);
        const up = document.createElement("button");
        up.type = "button";
        up.className = "library-parent-item";
        up.setAttribute("aria-label", `Up to ${parent.name}`);
        up.innerHTML = `<span class="library-parent-icon">←</span><span><strong>${escapeHtml(parent.name)}</strong><small>Parent folder</small></span>`;
        up.addEventListener("click", () => {
          libraryView.folderId = parent.id;
          renderDrillList();
          renderLibraryEditState();
        });
        els.drillList.appendChild(up);
      }
      for (const folder of childFolders(libraryView.root, libraryView.folderId)) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "library-folder-item";
        button.innerHTML = `<span class="library-folder-icon">▣</span><span><strong>${escapeHtml(folder.name)}</strong><small>${folderItemCount(libraryView.root, folder)} items</small></span><span class="folder-chevron">›</span>`;
        button.addEventListener("click", () => {
          libraryView.folderId = folder.id;
          renderDrillList();
          renderLibraryEditState();
        });
        els.drillList.appendChild(button);
      }
    }

    const allInRoot = libraryView.root === "builtin" ? builtInCatalog.drills : library.drills.filter(drill => !drill.customSkillId);
    const pool = query
      ? allInRoot.filter(drill => {
          const haystack = `${drill.name} ${drill.description || ""} ${(drill.tags || []).join(" ")} ${folderLabelForDrill(libraryView.root, drill)}`.toLowerCase();
          return haystack.includes(query);
        })
      : drillsInFolder(libraryView.root, libraryView.folderId);

    for (const drill of pool) {
      const source = libraryView.root;
      const card = document.createElement("article");
      card.className = "drill-library-card";
      const run = document.createElement("button");
      run.type = "button";
      run.className = "drill-library-open";
      const displayName = source === "builtin" ? builtInDisplayName(drill.name) : drill.name;
      const folderText = query ? folderLabelForDrill(source, drill) : "";
      const tagText = (drill.tags || []).slice(0, 3).join(" · ");
      run.innerHTML = `<span class="drill-card-copy"><strong>${escapeHtml(displayName)}</strong><small>${escapeHtml(drill.description || tagText || `${drill.nodes.length} graph nodes`)}${folderText ? ` · ${escapeHtml(folderText)}` : ""}</small></span><span class="drill-card-action">Run ›</span>`;
      run.addEventListener("click", () => selectLibraryDrill(source, drill, "run"));

      const edit = document.createElement("button");
      edit.type = "button";
      edit.className = "drill-card-edit";
      edit.setAttribute("aria-label", `Edit ${displayName}`);
      edit.title = source === "builtin" ? "View built-in drill" : "Edit drill";
      edit.textContent = "✎";
      edit.addEventListener("click", event => {
        event.stopPropagation();
        selectLibraryDrill(source, drill, "editor");
      });
      card.append(run, edit);
      els.drillList.appendChild(card);
    }

    if (!els.drillList.childElementCount) {
      const empty = document.createElement("div");
      empty.className = "library-empty";
      empty.innerHTML = libraryView.root === "user"
        ? `<strong>${query ? "No matching drills" : "This folder is empty"}</strong><span>${query ? "Try another search." : "Create a drill or folder here."}</span>`
        : `<strong>No matching presets</strong><span>Try another search.</span>`;
      els.drillList.appendChild(empty);
    }
    renderLibraryEditState();
  }

  function renderLibraryEditState() {
    if (!library || !builtInCatalog) return;
    const builtIn = isActiveBuiltIn();
    const currentFolder = libraryView.root === "user" ? folderById("user", libraryView.folderId) : null;
    els.newDrillBtn.hidden = libraryView.section === "training";
    els.newFolderBtn.hidden = libraryView.root !== "user";
    els.renameFolderBtn.hidden = libraryView.root !== "user" || !currentFolder;
    els.deleteFolderBtn.hidden = libraryView.root !== "user" || !currentFolder;
    els.copyBuiltInBtn.hidden = !builtIn;
    els.duplicateDrillBtn.hidden = builtIn;
    els.moveDrillBtn.hidden = builtIn;
    els.deleteDrillBtn.hidden = builtIn;

    els.drillNameInput.disabled = builtIn;
    els.addShotBtn.disabled = builtIn;
    els.addServeBtn.disabled = builtIn;
    els.addRandomBtn.disabled = builtIn;
    els.addDrillNodeBtn.disabled = builtIn;
    els.addCounterBtn.disabled = builtIn;
    els.deleteSelectionBtn.disabled = builtIn;
    if (els.inspectorDeleteBtn) els.inspectorDeleteBtn.disabled = builtIn;

    const inspector = els.inspectorContent;
    inspector.querySelectorAll("input,select,textarea,button").forEach(control => {
      if (!control.classList.contains("builtin-copy-inline")) control.disabled = builtIn;
    });
    inspector.querySelector(".builtin-readonly-note")?.remove();
    if (builtIn && activeDrill()) {
      const note = document.createElement("div");
      note.className = "builtin-readonly-note";
      note.innerHTML = `<div><strong>Built-in preset</strong><span>Play, preview and Live tuning are available. Copy it to My drills before editing the graph or shot settings.</span></div>`;
      const copy = document.createElement("button");
      copy.type = "button";
      copy.className = "button compact primary builtin-copy-inline";
      copy.textContent = "Copy to My drills";
      copy.addEventListener("click", copyActiveBuiltInToMyDrills);
      note.appendChild(copy);
      inspector.prepend(note);
    }

    const builtInCount = builtInCatalog.drills.length;
    const userCount = library.drills.filter(drill => !drill.customSkillId).length;
    els.libraryStatus.textContent = `${builtInCount} built-in · ${userCount} My drill${userCount === 1 ? "" : "s"}`;
  }

  function nodeHeightKey(drill, node) {
    return `${drill?.id || "drill"}:${node?.id || "node"}`;
  }

  function estimatedNodeHeight(drill, node) {
    if (isBallNode(node)) return 222;
    if (node.type === "random") return Math.max(112, 74 + (outgoing(drill, node.id).length + 1) * 27);
    if (node.type === "counter") return 116;
    return 112;
  }

  function nodeMinimumHeight(drill, node) {
    // Branch handles are positioned around the outside of Random/Repeater cards, so
    // these two types need enough body height for their ports even when their text is short.
    if (node.type === "random") return Math.max(108, 74 + (outgoing(drill, node.id).length + 1) * 27);
    if (node.type === "counter") return 108;
    return 0;
  }

  function nodeHeight(drill, node) {
    return nodeHeightCache.get(nodeHeightKey(drill, node)) || estimatedNodeHeight(drill, node);
  }

  function measureRenderedNodeHeights(drill) {
    let changed = false;
    els.nodeLayer.querySelectorAll(".flow-node[data-node-id]").forEach(article => {
      const node = getNode(drill, article.dataset.nodeId);
      if (!node) return;
      const measured = Math.max(1, Math.ceil(article.offsetHeight));
      const key = nodeHeightKey(drill, node);
      if (Math.abs((nodeHeightCache.get(key) || 0) - measured) > 1) {
        nodeHeightCache.set(key, measured);
        changed = true;
      }
    });
    return changed;
  }

  function graphLayoutMap(drill) {
    const map = new Map();
    if (!drill?.nodes?.length) return map;

    // Layer the graph by distance from START. Nodes in the same branch depth share
    // a row and are spread horizontally. This keeps the mobile reading direction
    // vertical while preventing sibling branches from being drawn on top of each other.
    const depth = new Map();
    const start = getNode(drill, drill.startNodeId);
    const queue = [];
    if (start) { depth.set(start.id, 0); queue.push(start); }
    while (queue.length) {
      const node = queue.shift();
      const d = depth.get(node.id) || 0;
      for (const edge of outgoing(drill, node.id)) {
        const target = getNode(drill, edge.target);
        if (!target || depth.has(target.id)) continue;
        depth.set(target.id, d + 1);
        queue.push(target);
      }
    }

    let orphanDepth = Math.max(0, ...depth.values()) + 1;
    for (const node of drill.nodes) {
      if (!depth.has(node.id)) depth.set(node.id, orphanDepth++);
    }

    const levels = new Map();
    for (const node of drill.nodes) {
      const d = depth.get(node.id) || 0;
      if (!levels.has(d)) levels.set(d, []);
      levels.get(d).push(node);
    }

    let y = 180;
    const horizontalGap = 48;
    const verticalGap = 92;
    for (const d of [...levels.keys()].sort((a,b) => a-b)) {
      const nodes = levels.get(d).slice().sort((a,b) => (a.y - b.y) || (a.x - b.x));
      const totalWidth = nodes.length * NODE_WIDTH + Math.max(0, nodes.length - 1) * horizontalGap;
      const startX = clamp(GRAPH_CENTER_X - totalWidth / 2, 40, SURFACE_WIDTH - totalWidth - 40, 40);
      let levelHeight = 0;
      nodes.forEach((node, index) => {
        map.set(node.id, { x: startX + index * (NODE_WIDTH + horizontalGap), y });
        levelHeight = Math.max(levelHeight, nodeHeight(drill, node));
      });
      y += levelHeight + verticalGap;
    }
    return map;
  }

  function visualNodePosition(drill, node) {
    return graphLayoutMap(drill).get(node.id) || { x: GRAPH_CENTER_X - NODE_WIDTH / 2, y: node.y };
  }

  function syntheticEndpointPositions(drill) {
    const positions = drill.nodes.map(node => ({ node, ...visualNodePosition(drill, node) }));
    if (!positions.length) return { start: { x: GRAPH_CENTER_X, y: 120 }, end: { x: GRAPH_CENTER_X, y: 330 } };
    const minY = Math.min(...positions.map(p => p.y));
    const maxY = Math.max(...positions.map(p => p.y + nodeHeight(drill, p.node)));
    return { start: { x: GRAPH_CENTER_X, y: Math.max(40, minY - 95) }, end: { x: GRAPH_CENTER_X, y: maxY + 75 } };
  }

  function outputPosition(drill, node, edge = null, slot = null, add = false) {
    const h = nodeHeight(drill, node);
    const pos = visualNodePosition(drill, node);
    if (node.type === "counter") {
      const actualSlot = slot || edge?.sourceSlot || "A";
      return { x: pos.x + (actualSlot === "A" ? NODE_WIDTH * .36 : NODE_WIDTH * .64), y: pos.y + h };
    }
    if (node.type === "random") {
      const edges = outgoing(drill, node.id);
      const index = add ? edges.length : Math.max(0, edges.findIndex(e => e.id === edge?.id));
      const count = Math.max(1, edges.length + (add ? 1 : 0));
      return { x: pos.x + NODE_WIDTH * ((index + 1) / (count + 1)), y: pos.y + h };
    }
    return { x: pos.x + NODE_WIDTH / 2, y: pos.y + h };
  }

  function endsAtImplicitEnd(drill, node) {
    return node.type === "counter" ? !edgeForSlot(drill, node.id, "B") : !outgoing(drill, node.id).length;
  }

  function repeatsPreviousStep(drill, node) {
    const step = getNode(drill, edgeForSlot(drill, node.id, "A")?.target);
    return (isBallNode(step) || step?.type === "drill") && outgoing(drill, step.id)[0]?.target === node.id;
  }

  function renderSyntheticEndpoints(drill) {
    const points = syntheticEndpointPositions(drill);
    const makeTerminal = (kind, label, point) => {
      const el = document.createElement("div");
      el.className = `flow-terminal ${kind}`;
      el.textContent = label;
      el.style.left = `${point.x - 55}px`;
      el.style.top = `${point.y - 22}px`;
      els.nodeLayer.appendChild(el);
      return el;
    };
    makeTerminal("start", "START", points.start);
    makeTerminal("end", "END", points.end);

    const drawSynthetic = (from, to) => {
      const d = `M ${from.x} ${from.y} C ${from.x} ${from.y + 38}, ${to.x} ${to.y - 38}, ${to.x} ${to.y}`;
      els.edgeLayer.appendChild(svg("path", { d, class: "synthetic-edge", "marker-end": "url(#arrow)" }));
    };

    const startNode = getNode(drill, drill.startNodeId);
    if (startNode) {
      const pos = visualNodePosition(drill, startNode);
      const target = { x: pos.x + NODE_WIDTH / 2, y: pos.y };
      const from = { x: points.start.x, y: points.start.y + 22 };
      drawSynthetic(from, target);
    } else {
      const from = { x: points.start.x, y: points.start.y + 22 };
      const to = { x: points.end.x, y: points.end.y - 22 };
      drawSynthetic(from, to);
    }

    const terminals = drill.nodes.filter(node => endsAtImplicitEnd(drill, node));
    terminals.forEach((node, index) => {
      const from = outputPosition(drill, node, null, "B");
      const to = { x: points.end.x + (index - (terminals.length - 1)/2) * 12, y: points.end.y - 22 };
      drawSynthetic(from, to);
    });
  }

  function renderGraph(heightReflowPass = false) {
    const drill = activeDrill();
    els.nodeLayer.replaceChildren();
    els.edgeLayer.replaceChildren();
    if (!drill) return;

    for (const node of drill.nodes) {
      const article = document.createElement("article");
      article.className = `flow-node ${node.type}`;
      article.dataset.nodeId = node.id;
      const displayPos = visualNodePosition(drill, node);
      article.style.left = `${displayPos.x}px`;
      article.style.top = `${displayPos.y}px`;
      const minHeight = nodeMinimumHeight(drill, node);
      if (minHeight) article.style.minHeight = `${minHeight}px`;
      if (selection?.kind === "node" && selection.id === node.id) article.classList.add("selected");
      if (activeNodeRef?.drillId === drill.id && activeNodeRef?.nodeId === node.id) article.classList.add("playing");

      const band = document.createElement("div");
      band.className = "node-band";
      article.appendChild(band);

      const body = document.createElement("div");
      body.className = "node-body";
      const titleRow = document.createElement("div");
      titleRow.className = "node-title-row";
      const title = document.createElement("h3");
      title.className = "node-title";
      title.textContent = node.label;
      const kind = document.createElement("span");
      kind.className = "node-kind";
      kind.textContent = node.type === "shot" ? "Shot" : node.type === "serve" ? "Serve" : node.type === "random" ? "Random" : node.type === "drill" ? "Sub-drill" : "Repeater";
      titleRow.append(title, kind);
      body.appendChild(titleRow);

      const summary = document.createElement("div");
      summary.className = "node-summary";
      if (isBallNode(node)) {
        const p = node.params;
        const prediction = predictTrajectory(p, null, trajectoryOptionsForNode(node, true));
        summary.innerHTML = `
          <div class="shot-metrics">
            <span class="shot-metric speed-metric" title="Ball speed"><span class="metric-icon speed-icon" aria-hidden="true"><span class="speed-ball"></span></span><span class="shot-metric-value">${fmt(p.speedMps,1)}</span><span class="shot-metric-unit">m/s</span></span>
            <span class="shot-metric spin-metric" title="${p.spinRps < 0 ? "Underspin" : p.spinRps > 0 ? "Topspin" : "No spin"}"><span class="metric-icon spin-ball-icon ${p.spinRps < 0 ? "underspin" : p.spinRps > 0 ? "topspin" : "no-spin"}" aria-hidden="true"><span class="spin-ball-core"></span></span><span class="spin-direction-symbol ${p.spinRps < 0 ? "underspin" : p.spinRps > 0 ? "topspin" : "no-spin"}" aria-hidden="true">${p.spinRps < 0 ? "↓" : p.spinRps > 0 ? "↑" : "•"}</span><span class="shot-metric-value">${fmt(Math.abs(p.spinRps),1)}</span><span class="shot-metric-unit">rps</span></span>
          </div>
          <span class="clearance-chip">${clearanceHtml(prediction)}</span>`;
        body.appendChild(summary);
        const mini = document.createElement("div");
        mini.className = "mini-trajectory-grid";
        mini.innerHTML = `${miniTopTrajectorySvg(prediction)}${miniSideTrajectorySvg(prediction)}`;
        body.appendChild(mini);
      } else if (node.type === "random") {
        const branches = outgoing(drill, node.id);
        summary.innerHTML = `<strong>${branches.length} weighted paths</strong><br>${branches.length ? "One path is selected each visit" : "No path: set ends"}`;
        body.appendChild(summary);
      } else if (node.type === "drill") {
        const ref = getDrill(node.referencedDrillId);
        summary.innerHTML = `<strong>${escapeHtml(ref?.name || "Choose a drill")}</strong><br>Runs once, then continues`;
        body.appendChild(summary);
      } else {
        const runtime = runtimeCounterDisplay.get(`${drill.id}:${node.id}`);
        const total = repeatsPreviousStep(drill, node);
        const shownCount = runtime == null ? node.startCount + Number(total) : runtime;
        const countLabel = runtime == null
          ? (total ? (shownCount === 1 ? "iteration" : "iterations") : (shownCount === 1 ? "repeat" : "repeats"))
          : "remaining";
        summary.innerHTML = `<span class="repeater-count-chip">${shownCount}</span><span class="repeater-count-label">${countLabel}</span>`;
        body.appendChild(summary);
      }
      article.appendChild(body);

      const input = document.createElement("span");
      input.className = "port input";
      article.appendChild(input);

      renderOutputPorts(drill, node, article);

      article.addEventListener("pointerdown", onNodePointerDown);
      article.addEventListener("click", onNodeClick);
      els.nodeLayer.appendChild(article);
    }

    // Cards size themselves to their actual contents. Re-run once if a browser
    // measurement differs from the cached routing height so ports/edges/layout use
    // the same geometry as the visible card.
    if (measureRenderedNodeHeights(drill) && !heightReflowPass) {
      renderGraph(true);
      return;
    }

    renderEdges(drill);
    renderSyntheticEndpoints(drill);
  }

  function renderOutputPorts(drill, node, article) {
    if (isBallNode(node) || node.type === "drill") {
      const edge = outgoing(drill, node.id)[0] ?? null;
      article.appendChild(makePort(drill, node, edge, "next", false));
      return;
    }

    if (node.type === "counter") {
      for (const slot of ["A", "B"]) {
        const edge = edgeForSlot(drill, node.id, slot);
        const caption = document.createElement("span");
        caption.className = "port-caption";
        caption.style.top = `${slot === "A" ? 51 : 86}px`;
        caption.textContent = slot === "A" ? "Repeat" : "Finish";
        article.appendChild(caption);
        article.appendChild(makePort(drill, node, edge, slot, false));
      }
      return;
    }

    for (const edge of outgoing(drill, node.id)) article.appendChild(makePort(drill, node, edge, "branch", false));
    article.appendChild(makePort(drill, node, null, "branch", true));
  }

  function makePort(drill, node, edge, slot, add) {
    const pos = outputPosition(drill, node, edge, slot, add);
    const port = document.createElement("button");
    port.type = "button";
    port.className = `port output-port${add ? " add-port" : ""}${slot === "A" ? " slot-a" : ""}${slot === "B" ? " slot-b" : ""}`;
    const displayPos = visualNodePosition(drill, node);
    port.style.top = `${pos.y - displayPos.y}px`;
    port.classList.add("vertical-port");
    port.style.left = `${pos.x - displayPos.x - 8}px`;
    port.style.right = "auto";
    port.dataset.nodeId = node.id;
    port.dataset.edgeId = edge?.id || "";
    port.dataset.slot = slot;
    port.dataset.add = add ? "1" : "0";
    port.textContent = add ? "+" : slot === "A" ? "↻" : slot === "B" ? "✓" : "";
    if (slot === "A" || slot === "B") port.setAttribute("aria-label", slot === "A" ? "Repeat" : edge ? "Finish" : "Finish at END");
    port.title = edge ? "Drag to reconnect; drop in empty space to remove"
      : slot === "B" ? "Ends at END. Drag to connect to another step." : "Drag to create connection";
    port.addEventListener("pointerdown", onPortPointerDown);
    port.addEventListener("click", event => event.stopPropagation());
    return port;
  }

  function svg(name, attributes = {}) {
    const element = document.createElementNS("http://www.w3.org/2000/svg", name);
    for (const [key, value] of Object.entries(attributes)) {
      element.setAttribute(key, String(value));
    }
    return element;
  }

  function renderEdges(drill) {
    els.edgeLayer.replaceChildren();
    const defs = svg("defs");
    const marker = svg("marker", { id: "arrow", markerWidth: "10", markerHeight: "10", refX: "8", refY: "3", orient: "auto", markerUnits: "strokeWidth" });
    marker.appendChild(svg("path", { d: "M0,0 L0,6 L9,3 z", fill: "#75849a" }));
    defs.appendChild(marker);
    els.edgeLayer.appendChild(defs);

    const routed = [];
    const layout = graphLayoutMap(drill);

    // Routing order is permanently tied to the edge array, never selection.
    drill.edges.forEach(edge => {
      const source = getNode(drill, edge.source);
      const target = getNode(drill, edge.target);
      if (!source || !target) return;
      const from = outputPosition(drill, source, edge, edge.sourceSlot, false);
      const targetPos = layout.get(target.id);
      const to = { x: targetPos.x + NODE_WIDTH / 2, y: targetPos.y };
      const loopBack = source.type === "counter" && edge.sourceSlot === "A" && to.y <= from.y;
      const route = {
        path: `M ${from.x} ${from.y} C ${from.x} ${from.y + 52}, ${to.x} ${to.y - 52}, ${to.x} ${to.y}`,
        label: { x: (from.x + to.x) / 2 + 34, y: (from.y + to.y) / 2 },
      };
      if (loopBack) {
        const left = Math.min(...[...layout.values()]
          .filter(position => position.y >= to.y && position.y <= from.y).map(position => position.x));
        const x = Math.max(12, left - 46);
        route.path = `M ${from.x} ${from.y} C ${from.x} ${from.y + 38}, ${x} ${from.y + 38}, ${x} ${from.y + 10}
          L ${x} ${to.y - 24} Q ${x} ${to.y - 54}, ${to.x - 25} ${to.y - 34} Q ${to.x} ${to.y - 24}, ${to.x} ${to.y}`;
        route.label = { x: x + 6, y: layout.get(source.id).y - 22 };
      }
      routed.push({ edge, source, route, loopBack });
    });

    // Painting order may change for emphasis, but routes do not.
    routed.sort((a, b) => {
      const aSelected = selection?.kind === "edge" && selection.id === a.edge.id ? 1 : 0;
      const bSelected = selection?.kind === "edge" && selection.id === b.edge.id ? 1 : 0;
      const aActive = activeEdgeRef?.drillId === drill.id && activeEdgeRef?.edgeId === a.edge.id ? 1 : 0;
      const bActive = activeEdgeRef?.drillId === drill.id && activeEdgeRef?.edgeId === b.edge.id ? 1 : 0;
      return (aSelected + aActive) - (bSelected + bActive);
    });

    for (const { edge, source, route, loopBack } of routed) {
      const group = svg("g", { "data-edge-id": edge.id, class: "edge-group" });
      const underlay = svg("path", { d: route.path, class: "edge-underlay" });
      const hit = svg("path", { d: route.path, class: "edge-hit" });
      const path = svg("path", {
        d: route.path,
        class: `edge${selection?.kind === "edge" && selection.id === edge.id ? " selected" : ""}${activeEdgeRef?.drillId === drill.id && activeEdgeRef?.edgeId === edge.id ? " playing" : ""}`,
        "marker-end": "url(#arrow)"
      });
      group.append(underlay, hit, path);

      const labelParts = [];
      if (source.type === "random") labelParts.push(`w ${fmt(edge.weight)}`);
      if (source.type === "counter") labelParts.push(edge.sourceSlot === "A" ? "Repeat" : "Finish");
      labelParts.push(edgeTimingLabel(drill, edge));
      const label = labelParts.join(" · ");
      const width = Math.max(44, 15 + label.length * 7);
      const labelX = loopBack ? route.label.x + width / 2 : route.label.x;
      const rect = svg("rect", { x: String(labelX - width / 2), y: String(route.label.y - 11), width: String(width), height: "21", rx: "8", class: "edge-label-bg" });
      const text = svg("text", { x: String(labelX), y: String(route.label.y + 4), class: "edge-label" });
      text.textContent = label;
      group.append(rect, text);

      group.addEventListener("click", event => {
        event.stopPropagation();
        selection = { kind: "edge", id: edge.id };
        renderAll();
        openInspectorScreen();
      });
      els.edgeLayer.appendChild(group);
    }

    if (connectionDrag) {
      const source = getNode(drill, connectionDrag.sourceNodeId);
      if (source) {
        const edge = connectionDrag.edgeId ? getEdge(drill, connectionDrag.edgeId) : null;
        const from = outputPosition(drill, source, edge, connectionDrag.slot, connectionDrag.add);
        const to = connectionDrag.currentPoint;
        const path = `M ${from.x} ${from.y} C ${from.x + 90} ${from.y}, ${to.x - 90} ${to.y}, ${to.x} ${to.y}`;
        els.edgeLayer.appendChild(svg("path", { d: path, class: "temp-edge" }));
      }
    }
  }

  function nominalTimingContact(drill, node) {
    if (!isBallNode(node)) return null;
    const prediction = predictTrajectory(node.params, calibrationAtPose(drillPose(drill)), { serve: node.type === "serve", includePostBounce: true });
    return timingContactForShot({ params: node.params, nodeType: node.type }, prediction);
  }

  function edgeTimingRange(drill, edge) {
    const source = getNode(drill, edge.source);
    const target = getNode(drill, edge.target);
    if (isBallNode(source) && isBallNode(target)) {
      const cacheKey = JSON.stringify([source.params, source.variation, target.params, target.variation, activePlayerModel(), edge.autoSpeedPct, drillPose(drill), library.calibration.table]);
      if (timingRangeCache.has(cacheKey)) return timingRangeCache.get(cacheKey);
      const contactsFor = node => {
        const nominal = nominalTimingContact(drill, node);
        if (!node.variation?.enabled) return [nominal].filter(Boolean);
        const support = variationFeasibleSamples(node, node.variation);
        const stride = Math.max(1, Math.floor(support.length / 4));
        const sampled = support.filter((_, index) => index % stride === 0).slice(0, 5).map(point => timingContactForShot({ params: point.params, nodeType: node.type }, point.prediction));
        return [nominal, ...sampled].filter(Boolean);
      };
      const values = [];
      for (const contactA of contactsFor(source)) {
        for (const contactB of contactsFor(target)) {
          values.push(AdaptiveTiming.delaySeconds({
            contactA,
            contactB,
            targetType: target.type,
            table: library.calibration.table,
            playerModel: activePlayerModel(),
            edgeSpeedPct: edge.autoSpeedPct,
          }));
        }
      }
      if (values.length) {
        const range = [Math.max(1 / NOVA_LIMITS.frequencyHzMax, Math.min(...values)), Math.max(...values)];
        if (timingRangeCache.size > 80) timingRangeCache.clear();
        timingRangeCache.set(cacheKey, range);
        return range;
      }
    }
    return null;
  }

  function edgeTimingLabel(drill, edge) {
    if (inheritsRepeaterTiming(getNode(drill, edge.source), edge)) return "Use incoming timing";
    if (edge.timingMode !== "adaptive") return `M: ${fmt(edge.delaySeconds, 2)}s`;
    const range = edgeTimingRange(drill, edge);
    if (!range) return "A: dynamic";
    const [minimum, maximum] = range;
    return `A: ${fmt(minimum, 2)}s-${fmt(maximum, 2)}s`;
  }

  function applyGraphZoom(nextZoom, anchorClientX = null, anchorClientY = null) {
    const oldZoom = graphZoom;
    const zoom = clamp(nextZoom, MIN_GRAPH_ZOOM, MAX_GRAPH_ZOOM, oldZoom);
    if (Math.abs(zoom - oldZoom) < 0.0001) return;

    const viewportRect = els.graphViewport.getBoundingClientRect();
    const anchorX = anchorClientX == null
      ? els.graphViewport.clientWidth / 2
      : anchorClientX - viewportRect.left;
    const anchorY = anchorClientY == null
      ? els.graphViewport.clientHeight / 2
      : anchorClientY - viewportRect.top;

    // Keep the world coordinate underneath the pointer fixed while scaling.
    const worldX = (els.graphViewport.scrollLeft + anchorX) / oldZoom;
    const worldY = (els.graphViewport.scrollTop + anchorY) / oldZoom;

    graphZoom = zoom;
    els.graphWorld.style.transform = `scale(${graphZoom})`;
    els.graphSurface.style.width = `${SURFACE_WIDTH * graphZoom}px`;
    els.graphSurface.style.height = `${SURFACE_HEIGHT * graphZoom}px`;
    els.zoomIndicator.textContent = `${Math.round(graphZoom * 100)}%`;

    els.graphViewport.scrollLeft = worldX * graphZoom - anchorX;
    els.graphViewport.scrollTop = worldY * graphZoom - anchorY;
  }

  function onGraphWheel(event) {
    if (connectionDrag || canvasPan || poseDrag) return;
    event.preventDefault();

    let delta = event.deltaY;
    if (event.deltaMode === WheelEvent.DOM_DELTA_LINE) delta *= 16;
    else if (event.deltaMode === WheelEvent.DOM_DELTA_PAGE) delta *= els.graphViewport.clientHeight;

    // Exponential scaling behaves well for both wheel notches and trackpads.
    const factor = Math.exp(-delta * 0.00145);
    applyGraphZoom(graphZoom * factor, event.clientX, event.clientY);
  }

  function isCanvasBackgroundTarget(target) {
    if (!(target instanceof Element)) return false;
    return !target.closest(".flow-node, .edge-group, .output-port");
  }

  function onCanvasPointerDown(event) {
    if (event.button !== 0) return;
    if (connectionDrag || poseDrag) return;
    if (!isCanvasBackgroundTarget(event.target)) return;

    canvasPan = {
      pointerId: event.pointerId,
      startClientX: event.clientX,
      startClientY: event.clientY,
      startScrollLeft: els.graphViewport.scrollLeft,
      startScrollTop: els.graphViewport.scrollTop,
      moved: false,
    };

    els.graphViewport.classList.add("panning");
    els.graphViewport.setPointerCapture?.(event.pointerId);
    document.addEventListener("pointermove", onCanvasPointerMove);
    document.addEventListener("pointerup", onCanvasPointerUp, { once: true });
  }

  function onCanvasPointerMove(event) {
    if (!canvasPan || event.pointerId !== canvasPan.pointerId) return;
    const dx = event.clientX - canvasPan.startClientX;
    const dy = event.clientY - canvasPan.startClientY;

    if (!canvasPan.moved && Math.hypot(dx, dy) >= 4) {
      canvasPan.moved = true;
    }
    if (!canvasPan.moved) return;

    event.preventDefault();
    els.graphViewport.scrollLeft = canvasPan.startScrollLeft - dx;
    els.graphViewport.scrollTop = canvasPan.startScrollTop - dy;
  }

  function onCanvasPointerUp(event) {
    document.removeEventListener("pointermove", onCanvasPointerMove);
    if (!canvasPan) return;

    if (canvasPan.moved) {
      // Prevent the synthetic click after a drag from clearing selection.
      suppressClickUntil = performance.now() + 180;
    }

    els.graphViewport.releasePointerCapture?.(canvasPan.pointerId);
    els.graphViewport.classList.remove("panning");
    canvasPan = null;
  }

  function onNodePointerDown(event) {
    if (event.button !== 0 || event.target.closest(".output-port")) return;
    const article = event.currentTarget;
    const drill = activeDrill();
    const node = getNode(drill, article.dataset.nodeId);
    if (!node) return;
    selection = { kind: "node", id: node.id };
    renderAll();
    openInspectorScreen();
  }

  function onNodeClick(event) {
    event.stopPropagation();
    if (performance.now() < suppressClickUntil) return;
    selection = { kind: "node", id: event.currentTarget.dataset.nodeId };
    renderAll();
    openInspectorScreen();
  }

  function onPortPointerDown(event) {
    if (event.button !== 0) return;
    if (!activeDrillEditable()) { toast("Built-in presets are read-only. Copy it to My drills to change paths."); return; }
    event.preventDefault();
    event.stopPropagation();
    const drill = activeDrill();
    const port = event.currentTarget;
    connectionDrag = {
      sourceNodeId: port.dataset.nodeId,
      edgeId: port.dataset.edgeId || null,
      slot: port.dataset.slot,
      add: port.dataset.add === "1",
      currentPoint: clientToSurface(event.clientX, event.clientY),
    };
    els.modeText.textContent = "Drop on a node to connect; drop in empty space to disconnect";
    document.addEventListener("pointermove", onConnectionPointerMove);
    document.addEventListener("pointerup", onConnectionPointerUp, { once: true });
    renderGraph();
  }

  function onConnectionPointerMove(event) {
    if (!connectionDrag) return;
    connectionDrag.currentPoint = clientToSurface(event.clientX, event.clientY);
    document.querySelectorAll(".flow-node.drop-target").forEach(el => el.classList.remove("drop-target"));
    const targetElement = document.elementFromPoint(event.clientX, event.clientY)?.closest(".flow-node");
    targetElement?.classList.add("drop-target");
    renderEdges(activeDrill());
  }

  function onConnectionPointerUp(event) {
    document.removeEventListener("pointermove", onConnectionPointerMove);
    const drill = activeDrill();
    const drag = connectionDrag;
    connectionDrag = null;
    document.querySelectorAll(".flow-node.drop-target").forEach(el => el.classList.remove("drop-target"));
    els.modeText.textContent = "Drag background to pan · wheel to zoom";
    if (!drag || !drill) return;

    const targetElement = document.elementFromPoint(event.clientX, event.clientY)?.closest(".flow-node");
    const targetId = targetElement?.dataset.nodeId || null;
    const existing = drag.edgeId ? getEdge(drill, drag.edgeId) : null;

    if (!targetId) {
      if (existing) {
        drill.edges = drill.edges.filter(e => e.id !== existing.id);
        selection = null;
        commit({ message: "Path removed; this branch may now end the set" });
      } else renderAll();
      return;
    }

    if (existing) {
      existing.target = targetId;
      selection = { kind: "edge", id: existing.id };
      commit({ message: "Path reconnected" });
      return;
    }

    if ((drag.slot === "next" || drag.slot === "A" || drag.slot === "B") && edgeForSlot(drill, drag.sourceNodeId, drag.slot)) {
      toast("That output already has a path.");
      renderAll();
      return;
    }

    const edge = {
      id: makeId("edge"),
      source: drag.sourceNodeId,
      sourceSlot: drag.slot,
      target: targetId,
      weight: 1,
      delaySeconds: 0,
      timingMode: "adaptive",
      autoSpeedPct: 100,
    };
    drill.edges.push(edge);
    selection = { kind: "edge", id: edge.id };
    commit({ message: "Path created" });
  }

  function clientToSurface(clientX, clientY) {
    const rect = els.graphWorld.getBoundingClientRect();
    return {
      x: clamp((clientX - rect.left) / graphZoom, 0, SURFACE_WIDTH, 0),
      y: clamp((clientY - rect.top) / graphZoom, 0, SURFACE_HEIGHT, 0),
    };
  }

  function rectanglesOverlap(a, b, margin = 0) {
    return !(
      a.x2 + margin <= b.x1 ||
      a.x1 >= b.x2 + margin ||
      a.y2 + margin <= b.y1 ||
      a.y1 >= b.y2 + margin
    );
  }

  function nodeRectangle(drill, node, x = node.x, y = node.y) {
    return {
      x1: x,
      y1: y,
      x2: x + NODE_WIDTH,
      y2: y + nodeHeight(drill, node),
    };
  }

  function findFreeNodePosition(drill, node) {
    const viewportLeft = els.graphViewport.scrollLeft / graphZoom;
    const viewportTop = els.graphViewport.scrollTop / graphZoom;
    const viewportWidth = els.graphViewport.clientWidth / graphZoom;
    const viewportHeight = els.graphViewport.clientHeight / graphZoom;
    const nodeH = nodeHeight(drill, node);
    const baseX = clamp(
      viewportLeft + viewportWidth / 2 - NODE_WIDTH / 2,
      0,
      SURFACE_WIDTH - NODE_WIDTH,
      200
    );
    const baseY = clamp(
      viewportTop + viewportHeight / 2 - nodeH / 2,
      MIN_NODE_Y,
      SURFACE_HEIGHT - nodeH,
      200
    );

    const existing = drill.nodes.map(candidate => nodeRectangle(drill, candidate));
    const xStep = NODE_WIDTH + 34;
    const yStep = Math.max(146, nodeH + 30);
    const candidates = [{ x: baseX, y: baseY }];

    // Expanding rectangular spiral around the viewport centre.
    for (let ring = 1; ring <= 9; ring += 1) {
      for (let dx = -ring; dx <= ring; dx += 1) {
        candidates.push({ x: baseX + dx * xStep, y: baseY - ring * yStep });
        candidates.push({ x: baseX + dx * xStep, y: baseY + ring * yStep });
      }
      for (let dy = -ring + 1; dy <= ring - 1; dy += 1) {
        candidates.push({ x: baseX - ring * xStep, y: baseY + dy * yStep });
        candidates.push({ x: baseX + ring * xStep, y: baseY + dy * yStep });
      }
    }

    for (const raw of candidates) {
      const x = clamp(raw.x, 0, SURFACE_WIDTH - NODE_WIDTH, baseX);
      const y = clamp(raw.y, MIN_NODE_Y, SURFACE_HEIGHT - nodeH, baseY);
      const proposed = nodeRectangle(drill, node, x, y);
      if (existing.every(rect => !rectanglesOverlap(proposed, rect, 26))) {
        return { x, y };
      }
    }

    // Whole-surface fallback for a very dense graph.
    for (let y = MIN_NODE_Y; y <= SURFACE_HEIGHT - nodeH; y += yStep) {
      for (let x = 0; x <= SURFACE_WIDTH - NODE_WIDTH; x += xStep) {
        const proposed = nodeRectangle(drill, node, x, y);
        if (existing.every(rect => !rectanglesOverlap(proposed, rect, 20))) {
          return { x, y };
        }
      }
    }

    return { x: baseX, y: baseY };
  }

  function repeaterInsertion(drill, selectedEdge) {
    const isRepeatable = node => isBallNode(node) || node?.type === "drill";
    if (selectedEdge) {
      const source = getNode(drill, selectedEdge.source);
      return isRepeatable(source) ? { source, edge: selectedEdge } : null;
    }
    const selectedNode = selection?.kind === "node" ? getNode(drill, selection.id) : null;
    const source = selectedNode || drill.nodes.at(-1);
    if (!isRepeatable(source)) return null;
    const paths = outgoing(drill, source.id);
    return paths.length <= 1 ? { source, edge: paths[0] } : null;
  }

  function addNode(type, draft = {}) {
    if (!activeDrillEditable()) { toast("Copy this built-in preset to My drills before editing it."); return null; }
    let drill = activeDrill();
    if (!drill) {
      const created = defaultDrill("New drill");
      created.folderId = libraryView.root === "user" ? (libraryView.folderId || null) : null;
      library.drills.push(created);
      library.activeDrillSource = "user";
      library.activeDrillId = created.id;
      drill = created;
    }
    let node;
    if (isBallNodeType(type)) {
      node = type === "serve"
        ? makeServe(drill, String(draft.label || "Serve"))
        : makeShot(drill, String(draft.label || "Shot"));
      node.params = {
        speedMps: clamp(draft.speedMps, 1, 20, node.params.speedMps),
        spinRps: clamp(draft.spinRps, -120, 120, node.params.spinRps),
        elevationDeg: clamp(draft.elevationDeg, -20, 45, node.params.elevationDeg),
        aimDeg: clamp(draft.aimDeg, -60, 60, node.params.aimDeg),
      };
      node.variation = null;
    } else if (type === "random") {
      node = makeRandom(String(draft.label || "Weighted random"));
    } else if (type === "drill") {
      node = makeDrillNode(String(draft.label || "Sub-drill"), draft.referencedDrillId || allDrills().find(d => d.id !== drill.id)?.id || null);
    } else {
      node = makeCounter(String(draft.label || "Repeater"));
      node.startCount = Math.max(0, Math.round(finite(draft.startCount, 2)));
    }

    const selectedEdge = selection?.kind === "edge" ? getEdge(drill, selection.id) : null;
    const repeat = node.type === "counter" ? repeaterInsertion(drill, selectedEdge) : null;
    const mostRecentlyCreatedNode = drill.nodes.at(-1) || null;
    const previousStartNode = getNode(drill, drill.startNodeId);
    const placement = findFreeNodePosition(drill, node);
    node.x = placement.x;
    node.y = placement.y;
    drill.nodes.push(node);

    const connect = (source, target, sourceSlot = source.type === "counter" ? "B" : source.type === "random" ? "branch" : "next") => {
      drill.edges.push({ id: makeId("edge"), source: source.id, sourceSlot, target: target.id, weight: 1, delaySeconds: 0, timingMode: "adaptive", autoSpeedPct: 100 });
    };

    if (node.type === "serve") {
      // A serve begins the rally. Put it before the existing start rather than
      // attaching it to whichever node happened to be selected.
      drill.startNodeId = node.id;
      if (previousStartNode) connect(node, previousStartNode);
    } else if (!drill.startNodeId) {
      drill.startNodeId = node.id;
    } else if (repeat) {
      const finishTarget = repeat.edge && getNode(drill, repeat.edge.target);
      if (repeat.edge) repeat.edge.target = node.id;
      else connect(repeat.source, node);
      connect(node, repeat.source, "A");
      if (finishTarget) connect(node, finishTarget, "B");
    } else if (selectedEdge) {
      const oldTarget = selectedEdge.target;
      selectedEdge.target = node.id;
      connect(node, getNode(drill, oldTarget));
    } else if (mostRecentlyCreatedNode) {
      if (mostRecentlyCreatedNode.type === "random") {
        connect(mostRecentlyCreatedNode, node, "branch");
      } else {
        const sourceSlot = mostRecentlyCreatedNode.type === "counter" ? "B" : "next";
        if (!edgeForSlot(drill, mostRecentlyCreatedNode.id, sourceSlot)) {
          connect(mostRecentlyCreatedNode, node, sourceSlot);
        }
      }
    }

    selection = { kind: "node", id: node.id };
    commit({ message: `${node.label} added` });
    openInspectorScreen();
    return node;
  }

  function openAddNodeMenu() {
    if (!activeDrillEditable()) { toast("Copy this built-in preset to My drills before editing it."); return; }
    els.addNodeDialogTitle.textContent = "Add to drill";
    els.addNodeDialogSubtitle.textContent = selection?.kind === "edge" ? "The new step will be inserted into the selected path." : "The new step will follow the one you most recently added when possible.";
    els.addNodeChoicePanel.hidden = false;
    els.addNodeConfigPanel.hidden = true;
    els.addNodeConfigPanel.replaceChildren();
    els.addNodeDialog.showModal();
  }

  function openAddNodeConfig(type) {
    if (isBallNodeType(type)) {
      shotEditorMode = "intuitive";
      addNode(type);
      els.addNodeDialog.close();
      return;
    }
    els.addNodeChoicePanel.hidden = true;
    els.addNodeConfigPanel.hidden = false;
    const titles = { shot: "Add shot", serve: "Add serve", random: "Add random choice", counter: "Add repeat / loop", drill: "Add sub-drill" };
    els.addNodeDialogTitle.textContent = titles[type] || "Add node";
    els.addNodeDialogSubtitle.textContent = "Set the step, then add it.";
    if (type === "random") {
      els.addNodeConfigPanel.innerHTML = `<label class="field"><span>Name</span><input id="newNodeNameField" type="text" maxlength="90" value="Weighted random"></label><p class="helper">After creating it, add branches from the node or use + with the random node selected.</p><div class="dialog-action-row"><button id="cancelCreateNodeBtn" class="button ghost" type="button">Cancel</button><button id="confirmCreateNodeBtn" class="button primary" type="button">Add random choice</button></div>`;
    } else if (type === "counter") {
      const drill = activeDrill();
      const edge = selection?.kind === "edge" && drill ? getEdge(drill, selection.id) : null;
      const repeat = drill && repeaterInsertion(drill, edge);
      const finish = repeat?.edge && getNode(drill, repeat.edge.target);
      els.addNodeDialogSubtitle.textContent = repeat
        ? `Repeat from “${repeat.source.label}”, then go to ${finish ? `“${finish.label}”` : "END"}.`
        : "Select a shot, serve or sub-drill in the graph to wire its repeat path automatically.";
      els.addNodeConfigPanel.innerHTML = `<label class="field"><span>Name</span><input id="newNodeNameField" type="text" maxlength="90" value="Repeater"></label><label class="field"><span>${repeat ? "Total iterations" : "Repeat count"}</span><input id="newCounterStartField" data-total="${Boolean(repeat)}" type="number" min="${repeat ? 1 : 0}" max="100000" step="1" value="2"></label>${repeat ? '<p class="helper">Includes the first visit to the step.</p>' : ""}<div class="dialog-action-row"><button id="cancelCreateNodeBtn" class="button ghost" type="button">Cancel</button><button id="confirmCreateNodeBtn" class="button primary" type="button">Add repeater</button></div>`;
    } else {
      els.addNodeConfigPanel.innerHTML = `<label class="field"><span>Name</span><input id="newNodeNameField" type="text" maxlength="90" value="Sub-drill"></label><label class="field"><span>Reusable drill</span><select id="newReferencedDrillField">${drillOptions(null, activeDrill()?.id)}</select></label><div class="dialog-action-row"><button id="cancelCreateNodeBtn" class="button ghost" type="button">Cancel</button><button id="confirmCreateNodeBtn" class="button primary" type="button">Add sub-drill</button></div>`;
    }
    $("cancelCreateNodeBtn")?.addEventListener("click", () => { els.addNodeDialog.close(); });
    $("confirmCreateNodeBtn")?.addEventListener("click", () => {
      const draft = { label: $("newNodeNameField")?.value?.trim() || titles[type] };
      if (type === "counter") {
        const field = $("newCounterStartField");
        const offset = Number(field.dataset.total === "true");
        draft.startCount = clamp(field.value, offset, 100000, 2) - offset;
      }
      if (type === "drill") draft.referencedDrillId = $("newReferencedDrillField")?.value || null;
      addNode(type, draft);
      els.addNodeDialog.close();
    });
  }

  function deleteSelection(options = {}) {
    if (!activeDrillEditable()) { toast("Built-in presets are read-only. Copy it to My drills to edit."); return; }
    const drill = activeDrill();
    if (!drill || !selection) return;
    if (selection.kind === "edge") {
      drill.edges = drill.edges.filter(e => e.id !== selection.id);
      selection = null;
      inspectorOpen = false;
      document.body.classList.remove("details-open");
      commit({ message: "Path removed" });
      return;
    }

    const node = getNode(drill, selection.id);
    if (!node) return;
    const confirmed = options === true || options?.confirmed === true;
    if (!confirmed) {
      askConfirm(
        "Remove this node?",
        `Remove “${node.label}” from the drill? The previous and next nodes will be reconnected when there is one clear next path.`,
        () => deleteSelection({ confirmed: true }),
        { actionLabel: "Remove node", actionClass: "danger" }
      );
      return;
    }
    const incomingEdges = incoming(drill, node.id).map(edge => ({ ...edge }));
    const outgoingEdges = outgoing(drill, node.id).map(edge => ({ ...edge }));
    const singleSuccessor = outgoingEdges.length === 1 ? outgoingEdges[0] : null;
    drill.nodes = drill.nodes.filter(n => n.id !== node.id);
    drill.edges = drill.edges.filter(e => e.source !== node.id && e.target !== node.id);
    let repaired = 0;
    if (singleSuccessor && getNode(drill, singleSuccessor.target)) {
      for (const edge of incomingEdges) {
        if (edge.source === singleSuccessor.target || !getNode(drill, edge.source)) continue;
        drill.edges.push({
          ...edge,
          target: singleSuccessor.target,
          delaySeconds: singleSuccessor.delaySeconds,
          timingMode: singleSuccessor.timingMode,
          autoSpeedPct: singleSuccessor.autoSpeedPct,
        });
        repaired += 1;
      }
    }
    for (const candidate of drill.nodes) {
      if (candidate.type === "counter") candidate.clearOnNodeIds = candidate.clearOnNodeIds.filter(id => id !== node.id);
    }
    if (drill.startNodeId === node.id) {
      drill.startNodeId = singleSuccessor && getNode(drill, singleSuccessor.target)
        ? singleSuccessor.target
        : drill.nodes[0]?.id ?? null;
    }
    selection = null;
    inspectorOpen = false;
    document.body.classList.remove("details-open");
    commit({ message: repaired ? `Removed “${node.label}” and reconnected ${repaired} path${repaired === 1 ? "" : "s"}` : `Removed “${node.label}”` });
  }

  function renderInspector() {
    const drill = activeDrill();
    if (!drill || !selection) {
      document.body.classList.remove("ball-details");
      if (els.inspectorNameField) els.inspectorNameField.hidden = true;
      if (els.inspectorDeleteBtn) els.inspectorDeleteBtn.hidden = true;
      els.inspectorContent.innerHTML = `<div class="empty-inspector"><h2>Inspector</h2><p>Select a node or connection.</p></div>`;
      return;
    }
    if (selection.kind === "edge") {
      document.body.classList.remove("ball-details");
      if (els.inspectorNameField) els.inspectorNameField.hidden = true;
      if (els.inspectorDeleteBtn) els.inspectorDeleteBtn.hidden = true;
      const edge = getEdge(drill, selection.id);
      if (!edge) { selection = null; renderInspector(); return; }
      renderEdgeInspector(drill, edge);
      return;
    }
    const node = getNode(drill, selection.id);
    if (!node) { selection = null; renderInspector(); return; }
    renderNodeInspector(drill, node);
  }

  function nodeOptions(drill, selectedId = null, includeNone = true) {
    const options = [];
    if (includeNone) options.push(`<option value="">End set — no next node</option>`);
    for (const node of drill.nodes) {
      options.push(`<option value="${attr(node.id)}"${node.id === selectedId ? " selected" : ""}>${escapeHtml(node.label)} · ${node.type}</option>`);
    }
    return options.join("");
  }

  function drillOptions(selectedId, excludeId) {
    const rows = [`<option value="">Choose reusable drill</option>`];
    for (const drill of allDrills()) {
      if (drill.id === excludeId) continue;
      rows.push(`<option value="${attr(drill.id)}"${drill.id === selectedId ? " selected" : ""}>${escapeHtml(drill.name)}</option>`);
    }
    return rows.join("");
  }

  function renderNodeInspector(drill, node) {
    document.body.classList.toggle("ball-details", isBallNode(node));
    if (els.inspectorNameField) { els.inspectorNameField.hidden = false; els.inspectorNameField.value = node.label; }
    if (els.inspectorDeleteBtn) {
      els.inspectorDeleteBtn.hidden = false;
      els.inspectorDeleteBtn.disabled = !activeDrillEditable();
    }
    let html = "";

    if (isBallNode(node)) html += shotInspectorHtml(node) + ballOutputHtml(drill, node);
    else if (node.type === "random") html += randomInspectorHtml(drill, node);
    else if (node.type === "drill") html += drillNodeInspectorHtml(drill, node);
    else html += counterInspectorHtml(drill, node);

    html += incomingHtml(drill, node);
    els.inspectorContent.innerHTML = html;
    bindCommonInspector(drill, node);
    if (isBallNode(node)) bindShotInspector(drill, node);
    else if (node.type === "random") bindRandomInspector(drill, node);
    else if (node.type === "drill") bindDrillNodeInspector(drill, node);
    else bindCounterInspector(drill, node);
    bindConnectionRows(drill);
  }

  function shotInspectorHtml(node) {
    return `
      <div class="shot-editor-tabs" role="tablist" aria-label="Shot editor mode">
        <button type="button" role="tab" data-shot-editor-mode="intuitive" aria-selected="${shotEditorMode === "intuitive"}" class="${shotEditorMode === "intuitive" ? "active" : ""}">Intuitive</button>
        <button type="button" role="tab" data-shot-editor-mode="manual" aria-selected="${shotEditorMode === "manual"}" class="${shotEditorMode === "manual" ? "active" : ""}">Manual</button>
      </div>
      ${shotEditorMode === "manual" ? manualShotInspectorHtml(node) : intuitiveShotInspectorHtml(node)}
    `;
  }

  const INTUITIVE_RANGE_SPECS = Object.freeze({
    depth: Object.freeze({ label: "From net", unit: "cm", min: 0, max: 137, step: 1, decimals: 0 }),
    lateral: Object.freeze({ label: "From center", unit: "cm", min: -76, max: 76, step: 1, decimals: 0 }),
    speed: Object.freeze({ label: "Speed", unit: "m/s", min: 1, max: 20, step: .1, decimals: 1 }),
    spin: Object.freeze({ label: "Spin", unit: "rps", min: -120, max: 120, step: 1, decimals: 0 }),
    elevation: Object.freeze({ label: "Elevation", unit: "°", min: -20, max: 45, step: .5, decimals: 1 }),
    aim: Object.freeze({ label: "Aim left/right", unit: "°", min: -60, max: 60, step: .5, decimals: 1 }),
    clearance: Object.freeze({ label: "Net clearance", unit: "cm", min: -30, max: 100, step: .1, decimals: 1 }),
  });

  function intuitiveRangeHtml(key, values, domain, mode = "intuitive") {
    const spec = INTUITIVE_RANGE_SPECS[key];
    const min = domain?.[0] ?? spec.min, max = domain?.[1] ?? spec.max;
    const span = Math.max(spec.step, max - min);
    const minPct = (values[0] - min) / span * 100;
    const maxPct = (values[1] - min) / span * 100;
    return `<label class="intuitive-range-control" data-${mode}-range="${key}" data-domain-min="${min}" data-domain-max="${max}">
      <span class="intuitive-range-heading"><strong>${spec.label}</strong><small>${spec.unit}</small></span>
      <span class="interval-row">
        <input class="interval-value interval-min" type="text" inputmode="decimal" maxlength="5" aria-label="Minimum ${spec.label.toLowerCase()}" value="${fmt(values[0], spec.decimals)}">
        <span class="dual-range" style="--range-start:${minPct}%;--range-end:${maxPct}%">
          <input class="range-min" type="range" min="${min}" max="${max}" step="${spec.step}" value="${values[0]}" aria-label="Minimum ${spec.label.toLowerCase()}">
          <input class="range-max" type="range" min="${min}" max="${max}" step="${spec.step}" value="${values[1]}" aria-label="Maximum ${spec.label.toLowerCase()}">
        </span>
        <input class="interval-value interval-max" type="text" inputmode="decimal" maxlength="5" aria-label="Maximum ${spec.label.toLowerCase()}" value="${fmt(values[1], spec.decimals)}">
      </span>
    </label>`;
  }

  const LANDING_VIEW = Object.freeze({ left: 11, netY: 22, width: 338, receiverHeight: 184, height: 218 });
  const ARC_COLORS = Object.freeze(["#55c98c", "#ff79c6", "#ffd166"]);

  function distributionQuantile(values, amount) {
    const sorted = [...values].filter(Number.isFinite).sort((a, b) => a - b);
    if (!sorted.length) return NaN;
    const position = (sorted.length - 1) * amount;
    const lower = Math.floor(position), upper = Math.ceil(position);
    return sorted[lower] + (sorted[upper] - sorted[lower]) * (position - lower);
  }

  function intervalPredictionSupport(node, variation, sampleLimit = 32) {
    const support = [...new Map(variationFeasibleSamples(node, variation)
      .map(sample => [JSON.stringify(sample.params), sample])).values()];
    const selected = support.length <= sampleLimit ? support : Array.from({ length: sampleLimit }, (_, index) =>
      support[Math.round(index * (support.length - 1) / (sampleLimit - 1))]);
    const options = trajectoryOptionsForNode(node, true);
    const predictions = selected
      .map(sample => novaFeasiblePrediction(sample.params, null, options))
      .filter(prediction => receiverPredictionValid(node, prediction));
    const nominal = novaFeasiblePrediction(node.params, null, options);
    const representative = receiverPredictionValid(node, nominal) ? nominal : predictions[0];
    if (representative && !predictions.length) predictions.push(representative);
    return { predictions, representative };
  }

  function intuitiveLandingSvg(node, prediction, selections, serve, variation, exact = false) {
    const table = prediction.table;
    const { left, netY, width, receiverHeight, height } = LANDING_VIEW;
    const sx = lateralCm => left + (lateralCm + table.width * 50) / (table.width * 100) * width;
    const sy = depthCm => netY + depthCm / (table.length * 50) * receiverHeight;
    const syWorld = x => x <= table.length / 2
      ? clamp(x / (table.length / 2), 0, 1, 0) * netY
      : netY + clamp((x - table.length / 2) / (table.length / 2), 0, 1, 0) * receiverHeight;
    const landing = receiverLanding(prediction, serve);
    const landingDepthCm = landing ? (landing.x - table.length / 2) * 100 : NaN;
    const landingLateralCm = landing ? landing.y * 100 : NaN;
    const exactLandingVisible = exact && landingDepthCm >= 0 && landingDepthCm <= table.length * 50
      && Math.abs(landingLateralCm) <= table.width * 50;
    const target = exact
      ? exactLandingVisible
        ? `<circle class="landing-target-point-halo" cx="${sx(landingLateralCm)}" cy="${sy(landingDepthCm)}" r="13"/><circle class="landing-target-point" cx="${sx(landingLateralCm)}" cy="${sy(landingDepthCm)}" r="6"/>`
        : ""
      : `<g class="landing-target" data-landing-drag="move"><rect class="landing-target-rectangle" x="${sx(selections.lateral[0])}" y="${sy(selections.depth[0])}" width="${Math.max(3, sx(selections.lateral[1]) - sx(selections.lateral[0]))}" height="${Math.max(3, sy(selections.depth[1]) - sy(selections.depth[0]))}"/><circle class="landing-range-handle nw" data-landing-drag="nw" cx="${sx(selections.lateral[0])}" cy="${sy(selections.depth[0])}" r="7"/><circle class="landing-range-handle ne" data-landing-drag="ne" cx="${sx(selections.lateral[1])}" cy="${sy(selections.depth[0])}" r="7"/><circle class="landing-range-handle sw" data-landing-drag="sw" cx="${sx(selections.lateral[0])}" cy="${sy(selections.depth[1])}" r="7"/><circle class="landing-range-handle se" data-landing-drag="se" cx="${sx(selections.lateral[1])}" cy="${sy(selections.depth[1])}" r="7"/></g>`;
    const support = exact ? { predictions: [prediction], representative: prediction } : intervalPredictionSupport(node, variation, 18);
    const bounceKeys = ["landing", "secondBounce", "thirdBounce"];
    const bounceDistributions = bounceKeys.map((key, arc) => {
      const points = support.predictions.map(item => item?.[key]).filter(Boolean);
      if (points.length < 2) return "";
      const lateral = points.map(point => point.y * 100), longitudinal = points.map(point => point.x);
      const rect = (lo, hi, kind) => {
        const x1 = sx(distributionQuantile(lateral, lo)), x2 = sx(distributionQuantile(lateral, hi));
        const y1 = syWorld(distributionQuantile(longitudinal, lo)), y2 = syWorld(distributionQuantile(longitudinal, hi));
        return `<rect x="${Math.min(x1,x2)}" y="${Math.min(y1,y2)}" width="${Math.max(3,Math.abs(x2-x1))}" height="${Math.max(3,Math.abs(y2-y1))}" class="landing-bounce-distribution ${kind} arc-${arc + 1}"/>`;
      };
      return rect(.05,.95,"outer") + rect(.25,.75,"inner");
    }).join("");
    const landingAccent = serve ? ARC_COLORS[1] : ARC_COLORS[0];
    return `<div class="trajectory-view-shell" data-camera-shell="top"><button type="button" class="view-lock-button" data-camera-lock="top" aria-label="Unlock top-view camera" aria-pressed="true">🔒</button><svg id="intuitiveLandingTable" class="intuitive-landing-table${exact ? "" : " interactive"}" data-camera-view="top" viewBox="0 0 360 ${height}" role="img" ${exact ? "" : `tabindex="0" data-interactive-landing="true" data-depth-min="${selections.depth[0]}" data-depth-max="${selections.depth[1]}" data-lateral-min="${selections.lateral[0]}" data-lateral-max="${selections.lateral[1]}"`}
      style="--landing-accent:${landingAccent};--arc-1:${ARC_COLORS[0]};--arc-2:${ARC_COLORS[1]};--arc-3:${ARC_COLORS[2]}" aria-label="${exact ? "Selected" : "Interactive"} ${serve ? "serve" : "shot"} landing ${exact ? "point" : "range"} on the receiver side">
      <defs>
        <pattern id="landing-target-hatch" width="12" height="12" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
          <rect width="12" height="12" class="landing-target-pattern-base"/>
          <line x1="0" y1="0" x2="0" y2="12" class="landing-target-pattern-line"/>
        </pattern>
      </defs>
      <g data-camera-content>
      <rect x="${left}" y="0" width="${width}" height="${netY}" class="landing-table-surface landing-robot-strip"/>
      <rect x="${left}" y="${netY}" width="${width}" height="${receiverHeight}" rx="3" class="landing-table-surface landing-receiver-half"/>
      <line x1="${left}" y1="0" x2="${left}" y2="${netY + receiverHeight}" class="landing-table-edge"/>
      <line x1="${left + width}" y1="0" x2="${left + width}" y2="${netY + receiverHeight}" class="landing-table-edge"/>
      <line x1="${left}" y1="${netY + receiverHeight}" x2="${left + width}" y2="${netY + receiverHeight}" class="landing-table-edge"/>
      <text x="180" y="12" class="landing-side-label">${exact ? "ROBOT SIDE" : "DRAG RANGE OR CORNERS"}</text>
      <line x1="${left - 5}" y1="${netY}" x2="${left + width + 5}" y2="${netY}" class="landing-net"/>
      <text x="180" y="${netY - 5}" class="landing-net-label">NET</text>
      <line x1="${sx(0)}" y1="0" x2="${sx(0)}" y2="${netY + receiverHeight}" class="landing-centre-line"/>
      ${bounceDistributions}
      ${target}
      <text x="180" y="${height - 4}" class="landing-side-label">RECEIVER END</text>
      </g>
    </svg></div>`;
  }

  function receiverLanding(prediction, serve) { return serve ? prediction?.secondBounce : prediction?.landing; }

  function receiverPredictionValid(node, prediction) {
    if (!prediction) return false;
    if (node.type === "serve") return Boolean(prediction.serve?.valid);
    const landing = receiverLanding(prediction, false);
    return prediction.status !== "net" && prediction.status !== "edge" && !prediction.net?.hit
      && Boolean(prediction.net?.crossed && prediction.onTable && landing?.x >= prediction.table.length / 2);
  }

  function shotEnvelopeCloud(node, selections = null) {
    const key = JSON.stringify([node.type, library.calibration]);
    const values = list => [...new Set(list.map(value => rounded(value, 3)))].sort((a, b) => a - b);
    const hardware = novaFeasibleBounds(library.calibration);
    const speedModel = library.calibration.nova.speedModel;
    const levelSpeeds = [0, 2, 4, 4.5, 6, 8, 10].map(level =>
      LaunchModel.exitSpeedFromRaw(LaunchModel.rawFromLevel(level, library.calibration.nova), speedModel));
    const speeds = values([hardware.speed[0], hardware.speed[1], 4.6, 5.84, 8, 12, 16, ...levelSpeeds])
      .filter(value => value >= hardware.speed[0] - 1e-9 && value <= hardware.speed[1] + 1e-9);
    const spins = values([-60, -42, -28, -18, -13, 0, 13, 18, 28, 42, 60])
      .filter(value => value >= hardware.spin[0] - 1e-9 && value <= hardware.spin[1] + 1e-9);
    const elevations = values(node.type === "serve" ? [-20, -18, -16, -14, -12, -8, -4, 0, 12, 28, 30] : [-20, -12, -4, 4, 10.3, 20, 28, 30])
      .concat(hardware.elevation).filter(value => value >= hardware.elevation[0] - 1e-9 && value <= hardware.elevation[1] + 1e-9);
    const aims = values([-22, -20, -12, -6, 0, 6, 12, 20, 22, ...hardware.aim])
      .filter(value => value >= hardware.aim[0] - 1e-9 && value <= hardware.aim[1] + 1e-9);
    const collect = (target, speedValues, spinValues, elevationValues = elevations, aimValues = aims) => {
      for (const speedMps of speedValues) {
        const speedSpinLimit = LaunchModel.maxSpinRpsAtExitSpeed(speedMps, library.calibration.nova, speedModel);
        const coupledSpins = values([...spinValues, -speedSpinLimit, speedSpinLimit]);
        for (const spinRps of coupledSpins) for (const elevationDeg of elevationValues) for (const aimDeg of aimValues) {
      const params = { speedMps, spinRps, elevationDeg, aimDeg };
      const prediction = novaFeasiblePrediction(params, null, trajectoryOptionsForNode(node));
      if (!prediction) continue;
      const landing = receiverLanding(prediction, node.type === "serve");
      const valid = receiverPredictionValid(node, prediction);
      if (!valid || !landing || !Number.isFinite(prediction.net?.clearanceM)) continue;
      target.push({
        depth: (landing.x - prediction.table.length / 2) * 100,
        lateral: landing.y * 100,
        speed: speedMps, spin: spinRps, elevation: elevationDeg, aim: aimDeg, clearance: prediction.net.clearanceM * 100,
        params,
      });
      }
      }
    };
    let cloud = shotEnvelopeCache.get(key);
    if (!cloud) {
      cloud = [];
      collect(cloud, speeds, spins);
      shotEnvelopeCache.set(key, cloud);
    }
    // A preset or imported shot need not lie on the coarse shared grid. Add
    // this node's nominal to the returned support without polluting the cache
    // used by every other node of the same type.
    const supported = [...cloud];
    const nominalPrediction = novaFeasiblePrediction(node.params, null, trajectoryOptionsForNode(node));
    const nominalLanding = receiverLanding(nominalPrediction, node.type === "serve");
    if (receiverPredictionValid(node, nominalPrediction) && nominalLanding && Number.isFinite(nominalPrediction.net?.clearanceM)) {
      supported.push({
        depth: (nominalLanding.x - nominalPrediction.table.length / 2) * 100,
        lateral: nominalLanding.y * 100,
        speed: node.params.speedMps, spin: node.params.spinRps,
        elevation: node.params.elevationDeg, aim: node.params.aimDeg,
        clearance: nominalPrediction.net.clearanceM * 100,
        params: { ...node.params },
      });
    }
    if (!selections) return supported;
    const endpoints = range => values([range[0], (range[0] + range[1]) / 2, range[1]]);
    const localValues = (key, fallback, offsets) => values([
      ...(selections[key] ? endpoints(selections[key]) : fallback),
      ...offsets.map(offset => node.params[key === "elevation" ? "elevationDeg" : "aimDeg"] + offset),
    ]).filter(value => value >= hardware[key][0] - 1e-9 && value <= hardware[key][1] + 1e-9);
    const supplemental = [];
    collect(supplemental, endpoints(selections.speed), endpoints(selections.spin),
      localValues("elevation", elevations, [-3, -2, -1, 0, 1, 2, 3]),
      localValues("aim", aims, [-4, -2, -1, 0, 1, 2, 4]));
    return supported.concat(supplemental);
  }

  function progressiveEnvelopeParameters(node, selections) {
    const values = list => [...new Set(list.map(value => rounded(value, 3)))].sort((a, b) => a - b);
    const endpoints = range => values([range[0], (range[0] + range[1]) / 2, range[1]]);
    const hardware = novaFeasibleBounds(library.calibration);
    const elevationFallback = values([
      ...(node.type === "serve" ? [-20, -18, -16, -14, -12, -8, -4, 0, 12, 28, 30] : [-20, -12, -4, 4, 10.3, 20, 28, 30]),
      ...hardware.elevation,
    ]).filter(value => value >= hardware.elevation[0] - 1e-9 && value <= hardware.elevation[1] + 1e-9);
    const aimFallback = values([-22, -20, -12, -6, 0, 6, 12, 20, 22, ...hardware.aim])
      .filter(value => value >= hardware.aim[0] - 1e-9 && value <= hardware.aim[1] + 1e-9);
    const localValues = (key, fallback, offsets) => values([
      ...(selections[key] ? endpoints(selections[key]) : fallback),
      ...offsets.map(offset => node.params[key === "elevation" ? "elevationDeg" : "aimDeg"] + offset),
    ]).filter(value => value >= hardware[key][0] - 1e-9 && value <= hardware[key][1] + 1e-9);
    const speedModel = library.calibration.nova.speedModel;
    const elevations = localValues("elevation", elevationFallback, [-3, -2, -1, 0, 1, 2, 3]);
    const aims = localValues("aim", aimFallback, [-4, -2, -1, 0, 1, 2, 4]);
    const parameters = [];
    for (const speedMps of endpoints(selections.speed)) {
      const speedSpinLimit = LaunchModel.maxSpinRpsAtExitSpeed(speedMps, library.calibration.nova, speedModel);
      const spins = values([...endpoints(selections.spin), -speedSpinLimit, speedSpinLimit]);
      for (const spinRps of spins) for (const elevationDeg of elevations) for (const aimDeg of aims) {
        parameters.push({ speedMps, spinRps, elevationDeg, aimDeg });
      }
    }
    return parameters;
  }

  async function progressiveShotEnvelopeCloud(node, selections, isCurrent, onProgress) {
    // The shared coarse cloud is built when the editor opens. The local cloud
    // changes with every gesture, so evaluate it in short slices instead of
    // monopolising the main thread after pointerup.
    const supported = shotEnvelopeCloud(node);
    const parameters = progressiveEnvelopeParameters(node, selections);
    const supplemental = [];
    const options = trajectoryOptionsForNode(node);
    let index = 0;
    while (index < parameters.length) {
      const sliceStarted = performance.now();
      do {
        const params = parameters[index++];
        const prediction = novaFeasiblePrediction(params, null, options);
        const landing = receiverLanding(prediction, node.type === "serve");
        if (receiverPredictionValid(node, prediction) && landing && Number.isFinite(prediction.net?.clearanceM)) {
          supplemental.push({
            depth: (landing.x - prediction.table.length / 2) * 100,
            lateral: landing.y * 100,
            speed: params.speedMps, spin: params.spinRps,
            elevation: params.elevationDeg, aim: params.aimDeg,
            clearance: prediction.net.clearanceM * 100,
            params,
          });
        }
      } while (index < parameters.length && performance.now() - sliceStarted < 6);
      if (!isCurrent()) return null;
      onProgress?.(index, parameters.length, supplemental.length);
      if (index < parameters.length) await yieldToUi();
    }
    return supported.concat(supplemental);
  }

  function envelopeDomains(cloud, selections, table) {
    const hardware = novaFeasibleBounds(library.calibration);
    const hard = {
      depth: [0, table.length * 50], lateral: [-table.width * 50, table.width * 50],
      speed: hardware.speed, spin: hardware.spin, elevation: hardware.elevation, aim: hardware.aim, clearance: [-30, 100],
    };
    // An interval is an allowed set, so its UI domain is only bounded by the
    // table/editor and hardware limits. Feasibility belongs to the sampler;
    // conditioning these endpoints on other selections made widening one
    // interval unexpectedly shrink another.
    return Object.fromEntries(Object.entries(hard).map(([key, range]) => [key, [...range]]));
  }

  function intuitiveSelections(node, prediction, variation) {
    const table = prediction.table;
    const landing = receiverLanding(prediction, node.type === "serve") || { x: table.length * .75, y: 0 };
    const placement = variation?.placement || {};
    const rectangle = Number.isFinite(placement.depthMinCm);
    return {
      depth: rectangle ? [placement.depthMinCm, placement.depthMaxCm] : [Math.max(0, (landing.x - table.length / 2) * 100 - (placement.depthCm || 0)), Math.min(table.length * 50, (landing.x - table.length / 2) * 100 + (placement.depthCm || 0))],
      lateral: rectangle ? [placement.lateralMinCm, placement.lateralMaxCm] : [Math.max(-table.width * 50, landing.y * 100 - (placement.lateralCm || 0)), Math.min(table.width * 50, landing.y * 100 + (placement.lateralCm || 0))],
      speed: variation ? [variation.speed.minMps, variation.speed.maxMps] : [1, 20],
      spin: variation ? [variation.spin.minRps, variation.spin.maxRps] : [-120, 120],
      clearance: variation ? [variation.clearance.minCm, variation.clearance.maxCm] : [0, 30],
    };
  }

  function intuitiveShotInspectorHtml(node) {
    const p = node.params;
    const serve = node.type === "serve";
    const options = trajectoryOptionsForNode(node, true);
    const prediction = novaFeasiblePrediction(p, null, options) || predictTrajectory(p, null, options);
    const variation = node.variation?.enabled
      ? ShotVariation.normalizeVariation(node.variation, p, prediction.net?.clearanceM)
      : defaultIntuitiveVariation(node);
    const selections = intuitiveSelections(node, prediction, variation);
    const domains = envelopeDomains(shotEnvelopeCloud(node), selections, prediction.table);
    return `
      <section class="intuitive-editor">
        ${intuitiveLandingSvg(node, prediction, selections, serve, variation)}
        <div id="intuitiveComputeStatus" class="intuitive-compute-status" role="status" aria-live="polite" hidden>
          <span class="intuitive-compute-spinner" aria-hidden="true"></span>
          <span class="intuitive-compute-copy">Updating preview…</span>
          <span class="intuitive-compute-track" aria-hidden="true"><span></span></span>
        </div>
        ${intervalSideTrajectorySvg(node, variation)}
        <div class="intuitive-intervals">
          ${intuitiveRangeHtml("speed", selections.speed, domains.speed)}
          ${intuitiveRangeHtml("spin", selections.spin, domains.spin)}
          ${intuitiveRangeHtml("clearance", selections.clearance, domains.clearance)}
        </div>
        <p id="intuitiveShotFeedback" class="intuitive-feedback" aria-live="polite"${intuitiveFeedbackByNodeId.has(node.id) ? "" : " hidden"}>${intuitiveFeedbackByNodeId.get(node.id) || ""}</p>
      </section>
    `;
  }

  function manualShotInspectorHtml(node) {
    const p = node.params;
    const serve = node.type === "serve";
    const requestedPrediction = predictTrajectory(p, null, trajectoryOptionsForNode(node, true));
    const projectedPrediction = novaFeasiblePrediction(p, null, trajectoryOptionsForNode(node, true));
    const prediction = projectedPrediction || requestedPrediction;
    const variation = node.variation?.enabled
      ? ShotVariation.normalizeVariation(node.variation, p, prediction.net?.clearanceM)
      : defaultIntuitiveVariation(node);
    let selections = {
      speed: [variation.speed.minMps, variation.speed.maxMps],
      spin: [variation.spin.minRps, variation.spin.maxRps],
      elevation: [variation.launch.minElevationDeg, variation.launch.maxElevationDeg],
      aim: [variation.launch.minAimDeg, variation.launch.maxAimDeg],
    };
    const domains = envelopeDomains(shotEnvelopeCloud(node), selections, prediction.table);
    selections = Object.fromEntries(Object.entries(selections).map(([key, range]) => {
      const lo = clamp(range[0], domains[key][0], domains[key][1], domains[key][0]);
      const hi = clamp(range[1], lo, domains[key][1], domains[key][1]);
      return [key, [lo, hi]];
    }));
    const warning = (!projectedPrediction ? novaRepresentationMessage(p) : trajectoryPlanWarning(node.label, prediction))
      ?.replace(/ The shot will still be sent\.$/, "") || "";
    const feedback = manualFeedbackByNodeId.get(node.id) || (warning ? `<strong class="trajectory-miss">${escapeHtml(warning)}</strong>` : "");
    return `
      <section class="manual-shot-editor">
        ${intuitiveLandingSvg(node, prediction, null, serve, variation, true)}
        ${intervalSideTrajectorySvg(node, variation)}
        <div class="intuitive-intervals">
          ${intuitiveRangeHtml("speed", selections.speed, domains.speed, "manual")}
          ${intuitiveRangeHtml("spin", selections.spin, domains.spin, "manual")}
          ${intuitiveRangeHtml("elevation", selections.elevation, domains.elevation, "manual")}
          ${intuitiveRangeHtml("aim", selections.aim, domains.aim, "manual")}
        </div>
        <p id="manualShotFeedback" class="intuitive-feedback" aria-live="polite"${feedback ? "" : " hidden"}>${feedback}</p>
      </section>
    `;
  }

  function randomInspectorHtml(drill, node) {
    const rows = outgoing(drill, node.id).map(edge => randomConnectionRowHtml(drill, edge)).join("");
    return `
      <p class="helper">Every visit chooses one path using relative weights. Branches may lead to shots, counters, or reusable drills.</p>
      <div class="add-row">
        <label class="field"><span>Add path to</span><select id="randomAddTarget">${nodeOptions(drill, null, false)}</select></label>
        <button id="randomAddBtn" class="button" type="button">Add</button>
      </div>
      <section class="connection-section">
        <h3>Weighted paths</h3>
        <div id="randomRows">${rows || `<p class="helper">No paths. Reaching this node currently ends the set.</p>`}</div>
      </section>
    `;
  }

  function drillNodeInspectorHtml(drill, node) {
    return `
      <label class="field"><span>Reusable drill</span><select id="referencedDrillField">${drillOptions(node.referencedDrillId, drill.id)}</select></label>
      <p class="helper">The selected drill runs until its path ends. Execution then returns here and follows this node’s outgoing path.</p>
      <section class="connection-section">
        <h3>After sub-drill completes…</h3>
        ${singleConnectionRowHtml(drill, node, outgoing(drill, node.id)[0] ?? null, "next")}
      </section>
    `;
  }

  function counterInspectorHtml(drill, node) {
    const offset = Number(repeatsPreviousStep(drill, node));
    const a = edgeForSlot(drill, node.id, "A");
    const b = edgeForSlot(drill, node.id, "B");
    const checkRows = drill.nodes
      .filter(candidate => candidate.id !== node.id)
      .map(candidate => `
        <label class="check-row">
          <input type="checkbox" data-clear-node="${attr(candidate.id)}"${node.clearOnNodeIds.includes(candidate.id) ? " checked" : ""}>
          <span>${escapeHtml(candidate.label)}</span>
        </label>
      `).join("");

    return `
      <div class="counter-state-card">If repetitions remain: subtract 1 and take Repeat. Otherwise reset to the starting value and take Finish. Repeater state resets for every set and every sub-drill call.</div>
      <label class="field"><span>${offset ? "Total iterations" : "Repeat count"}</span><input id="counterStartField" type="number" min="${offset}" max="${100000 + offset}" step="1" value="${node.startCount + offset}"></label>
      <section class="connection-section">
        <h3>Repeat output</h3>
        ${counterConnectionRowHtml(drill, node, a, "A")}
        <h3>Finish output</h3>
        ${counterConnectionRowHtml(drill, node, b, "B")}
      </section>
      <section class="connection-section">
        <h3>Reset when these nodes are triggered</h3>
        <p class="helper">Useful when another control-flow path should clear this Repeater’s memory.</p>
        <div class="check-list">${checkRows || `<p class="helper">No other nodes exist.</p>`}</div>
      </section>
    `;
  }

  function ballOutputHtml(drill, node) {
    return `
      <section class="connection-section node-output-section">
        <h3>Output</h3>
        ${singleConnectionRowHtml(drill, node, outgoing(drill, node.id)[0] ?? null, "next")}
      </section>
    `;
  }

  function incomingSourceOptions(drill, targetNodeId, selectedId = null) {
    return drill.nodes
      .filter(candidate => candidate.id !== targetNodeId)
      .map(candidate => `<option value="${attr(candidate.id)}"${candidate.id === selectedId ? " selected" : ""}>${escapeHtml(candidate.label)} · ${candidate.type}</option>`)
      .join("");
  }

  function incomingHtml(drill, node) {
    const edges = incoming(drill, node.id);
    return `
      <section class="connection-section node-input-section">
        <h3>Input</h3>
        <label class="field"><span>Drill START points to</span><select class="drill-start-node-field">${nodeOptions(drill, drill.startNodeId, false)}</select></label>
        ${edges.length ? edges.map(edge => {
          const source = getNode(drill, edge.source);
          const slot = source?.type === "counter" ? (edge.sourceSlot === "A" ? "Repeat" : "Finish") : source?.type === "random" ? "Weighted path" : "Next";
          return `<div class="connection-row incoming-connection-row">
            <label><span>Previous node · ${slot}</span><select class="incoming-source-field" data-edge-id="${attr(edge.id)}">${incomingSourceOptions(drill, node.id, edge.source)}</select></label>
            <button class="incoming-edge-button" data-edge-id="${attr(edge.id)}" type="button" title="Edit timing" aria-label="Edit incoming connection timing">${edgeTimingLabel(drill, edge)}</button>
            <button class="remove-connection" data-remove-edge="${attr(edge.id)}" type="button" title="Remove input">×</button>
          </div>`;
        }).join("") : `<p class="helper">No previous node points here${drill.startNodeId === node.id ? "; this is the START node" : ""}.</p>`}
        <div class="add-row add-input-row">
          <label class="field"><span>Add input from</span><select class="add-incoming-source-field"><option value="">Choose node</option>${incomingSourceOptions(drill, node.id)}</select></label>
          <button class="button add-incoming-button" type="button">Add</button>
        </div>
        <p class="helper">Choose END in an output to finish the set. START and END are part of the drill path even though they do not fire a ball.</p>
      </section>
    `;
  }

  function singleConnectionRowHtml(drill, node, edge, slot) {
    return `
      <div class="connection-row" data-edge-row="${attr(edge?.id || "")}">
        <label><span>Next node</span><select class="edge-target-field" data-edge-id="${attr(edge?.id || "")}" data-source-id="${attr(node.id)}" data-slot="${slot}">${nodeOptions(drill, edge?.target || null, true)}</select></label>
        <button class="remove-connection" data-remove-edge="${attr(edge?.id || "")}" type="button" title="Remove path"${edge ? "" : " disabled"}>×</button>
      </div>
      ${edge ? `<p class="edge-timing-help">Click the edge or its ${edgeTimingLabel(drill, edge)} label on the canvas to edit timing.</p>` : ""}
    `;
  }

  function randomConnectionRowHtml(drill, edge) {
    return `
      <div class="connection-row four">
        <label><span>Weight</span><input class="edge-weight-field" data-edge-id="${attr(edge.id)}" type="number" min="0.01" max="100000" step="0.01" value="${edge.weight}"></label>
        <label><span>Target</span><select class="edge-target-field" data-edge-id="${attr(edge.id)}">${nodeOptions(drill, edge.target, false)}</select></label>
        <button class="remove-connection" data-remove-edge="${attr(edge.id)}" type="button">×</button>
      </div>
      <p class="edge-timing-help">Timing: ${edgeTimingLabel(drill, edge)}. Click this edge on the canvas to change it.</p>
    `;
  }

  function counterConnectionRowHtml(drill, node, edge, slot) {
    return `
      <div class="connection-row" data-edge-row="${attr(edge?.id || "")}">
        <label><span>Target</span><select class="edge-target-field" data-edge-id="${attr(edge?.id || "")}" data-source-id="${attr(node.id)}" data-slot="${slot}">${nodeOptions(drill, edge?.target || null, true)}</select></label>
        <button class="remove-connection" data-remove-edge="${attr(edge?.id || "")}" type="button"${edge ? "" : " disabled"}>×</button>
      </div>
      ${edge ? `<p class="edge-timing-help">Click the ${slot === "A" ? "Repeat" : "Finish"} edge on the canvas to edit its ${edgeTimingLabel(drill, edge)} timing.</p>` : ""}
    `;
  }

  function bindCommonInspector(drill, node) {
    if (els.inspectorNameField) els.inspectorNameField.onchange = event => {
      const requested = event.target.value.trim() || typeDefaultName(node.type);
      node.label = isBallNode(node) ? uniqueShotName(drill, requested, node.id) : requested;
      if (isBallNode(node) && node.label !== requested) toast(`Ball renamed to “${node.label}” to keep ball names unique.`);
      commit();
    };
    els.inspectorContent.querySelectorAll(".incoming-edge-button").forEach(button => button.addEventListener("click", () => {
      selection = { kind: "edge", id: button.dataset.edgeId };
      renderAll();
    }));
  }

  function bindShotInspector(drill, node) {
    els.inspectorContent.querySelectorAll("[data-shot-editor-mode]").forEach(button => button.addEventListener("click", () => {
      const next = button.dataset.shotEditorMode === "manual" ? "manual" : "intuitive";
      if (next === shotEditorMode) return;
      shotEditorMode = next;
      renderInspector();
    }));
    if (shotEditorMode === "intuitive") {
      bindIntuitiveShotInspector(drill, node);
      bindTrajectoryViewCameras(node);
      return;
    }
    bindManualShotInspector(node);
    bindTrajectoryViewCameras(node);
  }

  function setIntuitiveFeedback(node, message, kind = "warning") {
    const className = kind === "safe" ? "trajectory-safe" : kind === "miss" ? "trajectory-miss" : "trajectory-warning";
    intuitiveFeedbackByNodeId.set(node.id, `<strong class="${className}">${escapeHtml(message)}</strong>`);
    const output = $("intuitiveShotFeedback");
    if (output) { output.hidden = false; output.innerHTML = intuitiveFeedbackByNodeId.get(node.id); }
  }

  function setIntuitiveComputeStatus(message, progress = 0) {
    const output = $("intuitiveComputeStatus");
    if (!output) return;
    output.hidden = false;
    output.querySelector(".intuitive-compute-copy").textContent = message;
    output.style.setProperty("--compute-progress", `${clamp(progress, 0, 1, 0) * 100}%`);
    output.closest(".intuitive-editor")?.classList.add("computing");
  }

  function clearIntuitiveComputeStatus() {
    const output = $("intuitiveComputeStatus");
    if (output) output.hidden = true;
    output?.closest(".intuitive-editor")?.classList.remove("computing");
  }

  function cancelIntuitiveComputation(node, message = "Release to update preview") {
    intuitiveComputeRevisions.set(node.id, (intuitiveComputeRevisions.get(node.id) || 0) + 1);
    setIntuitiveComputeStatus(message, 0);
  }

  function yieldToUi() {
    return new Promise(resolve => {
      const finish = () => setTimeout(resolve, 0);
      if (typeof requestAnimationFrame === "function") requestAnimationFrame(finish);
      else finish();
    });
  }

  function intervalRangeKey(container) {
    return container.dataset.intuitiveRange || container.dataset.manualRange;
  }

  function intuitiveRangeValues(container) {
    const key = intervalRangeKey(container);
    const spec = INTUITIVE_RANGE_SPECS[key];
    return [
      clamp(finite(container.querySelector(".interval-min").value, spec.min), spec.min, spec.max, spec.min),
      clamp(finite(container.querySelector(".interval-max").value, spec.max), spec.min, spec.max, spec.max),
    ];
  }

  function intervalContains(key, value, range) {
    // Text inputs intentionally show user-scale precision (whole centimetres,
    // tenths of m/s, and so on), while modeled outcomes retain more precision.
    // Treat the displayed endpoints as rounded buckets so editing any one
    // interval cannot accidentally exclude the currently valid shot.
    const tolerance = (INTUITIVE_RANGE_SPECS[key]?.step || 0) / 2 + 1e-9;
    return value >= range[0] - tolerance && value <= range[1] + tolerance;
  }

  function paintIntuitiveRange(container, values) {
    const key = intervalRangeKey(container);
    const spec = INTUITIVE_RANGE_SPECS[key];
    const [lo, hi] = values;
    container.querySelector(".interval-min").value = fmt(lo, spec.decimals);
    container.querySelector(".interval-max").value = fmt(hi, spec.decimals);
    container.querySelector(".range-min").value = lo;
    container.querySelector(".range-max").value = hi;
    const domainMin = finite(container.dataset.domainMin, spec.min);
    const domainMax = finite(container.dataset.domainMax, spec.max);
    const span = Math.max(spec.step, domainMax - domainMin);
    const track = container.querySelector(".dual-range");
    track.style.setProperty("--range-start", `${(lo - domainMin) / span * 100}%`);
    track.style.setProperty("--range-end", `${(hi - domainMin) / span * 100}%`);
  }

  function intuitivePlacementFromTable() {
    const svg = $("intuitiveLandingTable");
    if (!svg?.dataset.interactiveLanding) return null;
    return {
      depth: [finite(svg.dataset.depthMin), finite(svg.dataset.depthMax)],
      lateral: [finite(svg.dataset.lateralMin), finite(svg.dataset.lateralMax)],
    };
  }

  function applyIntuitiveShot(node) {
    let controls = Object.fromEntries([...els.inspectorContent.querySelectorAll("[data-intuitive-range]")]
      .map(container => [container.dataset.intuitiveRange, intuitiveRangeValues(container)]));
    controls = { ...(intuitivePlacementFromTable() || {}), ...controls };
    const revision = (intuitiveComputeRevisions.get(node.id) || 0) + 1;
    intuitiveComputeRevisions.set(node.id, revision);
    setIntuitiveComputeStatus("Finding playable shots…", .02);
    void applyIntuitiveShotProgressively(node, controls, revision).catch(error => {
      if (intuitiveComputeRevisions.get(node.id) !== revision) return;
      console.error("Could not update intuitive shot", error);
      clearIntuitiveComputeStatus();
      setIntuitiveFeedback(node, "The preview could not be updated. Try a smaller range.", "miss");
    });
  }

  async function applyIntuitiveShotProgressively(node, controls, revision) {
    const isCurrent = () => intuitiveComputeRevisions.get(node.id) === revision;
    await yieldToUi();
    if (!isCurrent()) return;
    const table = predictTrajectory(node.params, null, trajectoryOptionsForNode(node)).table;
    const cloud = await progressiveShotEnvelopeCloud(node, controls, isCurrent, (done, total, valid) => {
      const progress = total ? done / total : 1;
      setIntuitiveComputeStatus(`Checking shots ${Math.round(progress * 100)}% · ${valid} playable`, .05 + progress * .58);
    });
    if (!cloud || !isCurrent()) return;
    const feasiblePoints = cloud.filter(point => Object.keys(controls).every(key => intervalContains(key, point[key], controls[key])));
    if (!feasiblePoints.length) {
      clearIntuitiveComputeStatus();
      setIntuitiveFeedback(node, "No valid shot exists inside all five intervals.", "miss");
      return;
    }
    setIntuitiveComputeStatus(`Choosing from ${feasiblePoints.length} playable shots…`, .68);
    await yieldToUi();
    if (!isCurrent()) return;
    const target = {
      x: table.length / 2 + (controls.depth[0] + controls.depth[1]) / 200,
      y: (controls.lateral[0] + controls.lateral[1]) / 200,
    };
    const desiredSpeedMps = (controls.speed[0] + controls.speed[1]) / 2;
    const desiredSpinRps = (controls.spin[0] + controls.spin[1]) / 2;
    const targetClearanceM = (controls.clearance[0] + controls.clearance[1]) / 200;
    const centers = Object.fromEntries(Object.entries(controls).map(([key, range]) => [key, (range[0] + range[1]) / 2]));
    const spans = Object.fromEntries(Object.entries(controls).map(([key, range]) => [key, Math.max(INTUITIVE_RANGE_SPECS[key].step, range[1] - range[0])]));
    const fallbackPoint = feasiblePoints.reduce((best, point) => {
      const score = Object.keys(controls).reduce((sum, key) => sum + ((point[key] - centers[key]) / spans[key]) ** 2, 0);
      return !best || score < best.score ? { point, score } : best;
    }, null).point;
    const options = trajectoryOptionsForNode(node, true);
    const predictRaw = params => novaFeasiblePrediction(params, null, options);
    const predictReceiverLanding = params => {
      const raw = predictRaw(params);
      if (node.type !== "serve") return raw;
      return raw?.secondBounce ? { ...raw, landing: raw.secondBounce } : { ...raw, landing: null };
    };
    const solution = DrillAdjustments.solveShotGoals(
      { ...node.params, speedMps: desiredSpeedMps, spinRps: desiredSpinRps },
      { targetLanding: target, targetClearanceM, desiredSpeedMps, desiredSpinRps },
      predictReceiverLanding,
      {
        minSpeedMps: controls.speed[0], maxSpeedMps: controls.speed[1],
        minSpinRps: controls.spin[0], maxSpinRps: controls.spin[1],
        landingScaleM: .025, clearanceScaleM: .008, speedScaleMps: .8, spinScaleRps: 10,
        maxIterations: 10, maxEvaluations: 40,
      }
    );
    let candidateParams = solution?.params || fallbackPoint.params;
    let candidatePrediction = predictRaw(candidateParams);
    const candidateLanding = node.type === "serve" ? candidatePrediction?.secondBounce : candidatePrediction?.landing;
    let point = candidateLanding && Number.isFinite(candidatePrediction?.net?.clearanceM) ? {
      depth: (candidateLanding.x - candidatePrediction.table.length / 2) * 100,
      lateral: candidateLanding.y * 100,
      speed: candidateParams.speedMps, spin: candidateParams.spinRps,
      clearance: candidatePrediction.net.clearanceM * 100,
    } : null;
    let playable = receiverPredictionValid(node, candidatePrediction);
    const inside = point && Object.keys(controls).every(key => intervalContains(key, point[key], controls[key]));
    if (!playable || !inside) {
      candidateParams = fallbackPoint.params;
      candidatePrediction = predictRaw(candidateParams);
    }
    const params = {
      speedMps: rounded(candidateParams.speedMps, 2),
      spinRps: rounded(candidateParams.spinRps, 1),
      elevationDeg: rounded(candidateParams.elevationDeg, 1),
      aimDeg: rounded(candidateParams.aimDeg, 1),
    };
    const variation = ShotVariation.normalizeVariation({
      enabled: true,
      placement: {
        depthMinCm: controls.depth[0], depthMaxCm: controls.depth[1],
        lateralMinCm: controls.lateral[0], lateralMaxCm: controls.lateral[1],
      },
      speed: { minMps: controls.speed[0], maxMps: controls.speed[1] },
      spin: { minRps: controls.spin[0], maxRps: controls.spin[1] },
      clearance: { minCm: controls.clearance[0], maxCm: controls.clearance[1] },
    }, params, candidatePrediction.net?.clearanceM);
    const candidate = { ...node, params, variation };
    variationFeasibleSamplesCache.set(variationFeasibleSamplesKey(candidate, variation),
      feasibleSamplesFromEnvelope(candidate, feasiblePoints));
    setIntuitiveComputeStatus("Sampling the range…", .84);
    await yieldToUi();
    if (!isCurrent()) return;
    const profile = profileShotVariation(candidate, 12);
    if (!isCurrent()) return;
    node.params = params;
    node.variation = variation;
    shotVariationCache.clear();
    if (profile.ok) intuitiveFeedbackByNodeId.delete(node.id);
    else intuitiveFeedbackByNodeId.set(node.id, `<strong class="trajectory-miss">No valid shot exists inside all five intervals.</strong>`);
    setIntuitiveComputeStatus("Drawing trajectory details…", .96);
    await yieldToUi();
    if (!isCurrent()) return;
    saveLibrary();
    renderInspectorWithoutJumping();
    await yieldToUi();
    if (!isCurrent()) return;
    renderGraph();
    renderValidation();
  }

  function bindIntuitiveShotInspector(drill, node) {
    bindIntervalControls("[data-intuitive-range]", () => applyIntuitiveShot(node));
    bindInteractiveLandingTable(node);
  }

  const trajectoryCameraStates = new Map();

  function bindTrajectoryViewCameras(node) {
    els.inspectorContent.querySelectorAll("[data-camera-shell]").forEach(shell => {
      const view = shell.dataset.cameraShell;
      const svg = shell.querySelector(`[data-camera-view="${view}"]`);
      const content = svg?.querySelector("[data-camera-content]");
      const button = shell.querySelector(`[data-camera-lock="${view}"]`);
      if (!svg || !content || !button) return;
      const key = `${node.id}:${view}`;
      const state = trajectoryCameraStates.get(key) || { locked:true, scale:1, panX:0, panY:0 };
      trajectoryCameraStates.set(key, state);
      const viewBox = svg.viewBox.baseVal;
      const apply = () => {
        content.setAttribute("transform", `translate(${state.panX} ${state.panY}) scale(${state.scale})`);
        svg.dataset.cameraScale = state.scale;
        svg.dataset.cameraPanX = state.panX;
        svg.dataset.cameraPanY = state.panY;
        shell.classList.toggle("camera-unlocked", !state.locked);
        button.textContent = state.locked ? "🔒" : "🔓";
        button.setAttribute("aria-pressed", String(state.locked));
        button.setAttribute("aria-label", `${state.locked ? "Unlock" : "Lock"} ${view}-view camera`);
      };
      const svgPoint = event => {
        const rect = svg.getBoundingClientRect();
        return {
          x: viewBox.x + (event.clientX - rect.left) / rect.width * viewBox.width,
          y: viewBox.y + (event.clientY - rect.top) / rect.height * viewBox.height,
        };
      };
      const zoomAt = (nextScale, anchor) => {
        nextScale = clamp(nextScale, 1, 4, 1);
        const contentX = (anchor.x - state.panX) / state.scale;
        const contentY = (anchor.y - state.panY) / state.scale;
        state.panX = anchor.x - contentX * nextScale;
        state.panY = anchor.y - contentY * nextScale;
        state.scale = nextScale;
        apply();
      };
      button.addEventListener("click", () => { state.locked = !state.locked; apply(); });
      const pointers = new Map();
      let pinch = null;
      svg.addEventListener("pointerdown", event => {
        if (state.locked || event.target.closest?.("[data-landing-drag]")) return;
        const current = svgPoint(event);
        pointers.set(event.pointerId, { ...current, lastX:current.x, lastY:current.y });
        svg.setPointerCapture?.(event.pointerId);
        if (pointers.size >= 2) {
          const [a,b] = [...pointers.values()];
          pinch = {
            distance: Math.hypot(a.x-b.x,a.y-b.y),
            midpoint: { x:(a.x+b.x)/2, y:(a.y+b.y)/2 },
            scale:state.scale, panX:state.panX, panY:state.panY,
          };
        }
        event.preventDefault();
      });
      svg.addEventListener("pointermove", event => {
        if (state.locked || !pointers.has(event.pointerId)) return;
        const current = svgPoint(event), tracked = pointers.get(event.pointerId);
        pointers.set(event.pointerId, { ...current, lastX:tracked.lastX, lastY:tracked.lastY });
        if (pointers.size >= 2 && pinch) {
          const [a,b] = [...pointers.values()];
          const distance = Math.max(.001, Math.hypot(a.x-b.x,a.y-b.y));
          const midpoint = { x:(a.x+b.x)/2, y:(a.y+b.y)/2 };
          const nextScale = clamp(pinch.scale * distance / Math.max(.001,pinch.distance), 1, 4, 1);
          const contentX = (pinch.midpoint.x - pinch.panX) / pinch.scale;
          const contentY = (pinch.midpoint.y - pinch.panY) / pinch.scale;
          state.scale = nextScale;
          state.panX = midpoint.x - contentX * nextScale;
          state.panY = midpoint.y - contentY * nextScale;
        } else {
          state.panX += current.x - tracked.lastX;
          state.panY += current.y - tracked.lastY;
          pointers.set(event.pointerId, { ...current, lastX:current.x, lastY:current.y });
        }
        apply();
        event.preventDefault();
      });
      const release = event => {
        if (!pointers.has(event.pointerId)) return;
        pointers.delete(event.pointerId);
        pinch = null;
        for (const [id,current] of pointers) pointers.set(id,{...current,lastX:current.x,lastY:current.y});
        svg.releasePointerCapture?.(event.pointerId);
      };
      svg.addEventListener("pointerup", release);
      svg.addEventListener("pointercancel", release);
      svg.addEventListener("wheel", event => {
        if (state.locked) return;
        event.preventDefault();
        zoomAt(state.scale * Math.exp(-event.deltaY * .0015), svgPoint(event));
      }, { passive:false });
      apply();
    });
  }

  function bindInteractiveLandingTable(node) {
    const svg = $("intuitiveLandingTable");
    if (!svg?.dataset.interactiveLanding) return;
    const table = predictTrajectory(node.params, null, trajectoryOptionsForNode(node)).table;
    const view = LANDING_VIEW;
    const eventPoint = event => {
      const rect = svg.getBoundingClientRect();
      const x = (event.clientX - rect.left) / rect.width * 360;
      const y = (event.clientY - rect.top) / rect.height * view.height;
      const scale = finite(svg.dataset.cameraScale,1);
      const cameraX = (x - finite(svg.dataset.cameraPanX,0)) / scale;
      const cameraY = (y - finite(svg.dataset.cameraPanY,0)) / scale;
      return {
        lateral: clamp((cameraX - view.left) / view.width * table.width * 100 - table.width * 50, -table.width * 50, table.width * 50, 0),
        depth: clamp((cameraY - view.netY) / view.receiverHeight * table.length * 50, 0, table.length * 50, 0),
      };
    };
    const read = () => ({
      depth: [finite(svg.dataset.depthMin), finite(svg.dataset.depthMax)],
      lateral: [finite(svg.dataset.lateralMin), finite(svg.dataset.lateralMax)],
    });
    const write = ranges => {
      svg.dataset.depthMin = rounded(ranges.depth[0], 2);
      svg.dataset.depthMax = rounded(ranges.depth[1], 2);
      svg.dataset.lateralMin = rounded(ranges.lateral[0], 2);
      svg.dataset.lateralMax = rounded(ranges.lateral[1], 2);
      const sx = lateral => view.left + (lateral + table.width * 50) / (table.width * 100) * view.width;
      const sy = depth => view.netY + depth / (table.length * 50) * view.receiverHeight;
      const rectangle = svg.querySelector(".landing-target-rectangle");
      rectangle?.setAttribute("x", sx(ranges.lateral[0]));
      rectangle?.setAttribute("y", sy(ranges.depth[0]));
      rectangle?.setAttribute("width", Math.max(3, sx(ranges.lateral[1]) - sx(ranges.lateral[0])));
      rectangle?.setAttribute("height", Math.max(3, sy(ranges.depth[1]) - sy(ranges.depth[0])));
      const corners = {
        nw: [ranges.lateral[0], ranges.depth[0]], ne: [ranges.lateral[1], ranges.depth[0]],
        sw: [ranges.lateral[0], ranges.depth[1]], se: [ranges.lateral[1], ranges.depth[1]],
      };
      Object.entries(corners).forEach(([corner, point]) => {
        const handle = svg.querySelector(`.landing-range-handle.${corner}`);
        handle?.setAttribute("cx", sx(point[0])); handle?.setAttribute("cy", sy(point[1]));
      });
    };
    let drag = null;
    svg.addEventListener("pointerdown", event => {
      const target = event.target.closest?.("[data-landing-drag]");
      if (!target) return;
      cancelIntuitiveComputation(node);
      const mode = target.dataset.landingDrag;
      drag = { mode, start: eventPoint(event), ranges: read(), pointerId: event.pointerId };
      svg.setPointerCapture?.(event.pointerId);
      event.preventDefault();
    });
    svg.addEventListener("pointermove", event => {
      if (!drag || event.pointerId !== drag.pointerId) return;
      const next = eventPoint(event), ranges = { depth: [...drag.ranges.depth], lateral: [...drag.ranges.lateral] };
      if (["nw", "ne", "sw", "se"].includes(drag.mode)) {
        const fixedDepth = drag.mode[0] === "n" ? drag.ranges.depth[1] : drag.ranges.depth[0];
        const fixedLateral = drag.mode[1] === "w" ? drag.ranges.lateral[1] : drag.ranges.lateral[0];
        ranges.depth = [Math.min(next.depth, fixedDepth), Math.max(next.depth, fixedDepth)];
        ranges.lateral = [Math.min(next.lateral, fixedLateral), Math.max(next.lateral, fixedLateral)];
      } else {
        const depthSpan = ranges.depth[1] - ranges.depth[0], lateralSpan = ranges.lateral[1] - ranges.lateral[0];
        const depthShift = clamp(next.depth - drag.start.depth, -ranges.depth[0], table.length * 50 - ranges.depth[1], 0);
        const lateralShift = clamp(next.lateral - drag.start.lateral, -table.width * 50 - ranges.lateral[0], table.width * 50 - ranges.lateral[1], 0);
        ranges.depth = [ranges.depth[0] + depthShift, ranges.depth[0] + depthShift + depthSpan];
        ranges.lateral = [ranges.lateral[0] + lateralShift, ranges.lateral[0] + lateralShift + lateralSpan];
      }
      write(ranges);
      event.preventDefault();
    });
    const finish = event => {
      if (!drag || event.pointerId !== drag.pointerId) return;
      drag = null;
      svg.releasePointerCapture?.(event.pointerId);
      applyIntuitiveShot(node);
    };
    svg.addEventListener("pointerup", finish);
    svg.addEventListener("pointercancel", finish);
    svg.addEventListener("keydown", event => {
      const delta = { ArrowLeft: [-1,0], ArrowRight: [1,0], ArrowUp: [0,-1], ArrowDown: [0,1] }[event.key];
      if (!delta) return;
      const ranges = read();
      const lateralSpan = ranges.lateral[1] - ranges.lateral[0], depthSpan = ranges.depth[1] - ranges.depth[0];
      const lateralMin = clamp(ranges.lateral[0] + delta[0], -table.width * 50, table.width * 50 - lateralSpan, ranges.lateral[0]);
      const depthMin = clamp(ranges.depth[0] + delta[1], 0, table.length * 50 - depthSpan, ranges.depth[0]);
      write({ lateral: [lateralMin, lateralMin + lateralSpan], depth: [depthMin, depthMin + depthSpan] });
      event.preventDefault();
      applyIntuitiveShot(node);
    });
  }

  function bindIntervalControls(selector, apply) {
    const containers = [...els.inspectorContent.querySelectorAll(selector)];
    containers.forEach(container => {
      const minText = container.querySelector(".interval-min");
      const maxText = container.querySelector(".interval-max");
      const minRange = container.querySelector(".range-min");
      const maxRange = container.querySelector(".range-max");
      let lastCommittedText = `${minText.value}\u0000${maxText.value}`;
      const paintTrackOnly = () => {
        const key = intervalRangeKey(container);
        const spec = INTUITIVE_RANGE_SPECS[key];
        const domainMin = finite(container.dataset.domainMin, spec.min);
        const domainMax = finite(container.dataset.domainMax, spec.max);
        const span = Math.max(spec.step, domainMax - domainMin);
        const lo = clamp(minRange.value, domainMin, domainMax, domainMin);
        const hi = clamp(maxRange.value, domainMin, domainMax, domainMax);
        const track = container.querySelector(".dual-range");
        track.style.setProperty("--range-start", `${(lo - domainMin) / span * 100}%`);
        track.style.setProperty("--range-end", `${(hi - domainMin) / span * 100}%`);
      };
      const sync = (source, commitChange = false) => {
        const textSource = source === minText || source === maxText;
        if (textSource && !commitChange) {
          const draft = source.value.trim();
          if (["", "-", ".", "-."].includes(draft)) return;
          const parsed = Number(draft);
          if (!Number.isFinite(parsed)) return;
          const key = intervalRangeKey(container);
          const spec = INTUITIVE_RANGE_SPECS[key];
          const domainMin = finite(container.dataset.domainMin, spec.min);
          const domainMax = finite(container.dataset.domainMax, spec.max);
          const inputMin = key === "clearance" ? spec.min : domainMin;
          (source === minText ? minRange : maxRange).value = clamp(parsed, inputMin, domainMax, parsed);
          paintTrackOnly();
          return;
        }
        let lo = source === minRange ? finite(minRange.value) : finite(minText.value, finite(minRange.value));
        let hi = source === maxRange ? finite(maxRange.value) : finite(maxText.value, finite(maxRange.value));
        const key = intervalRangeKey(container);
        const spec = INTUITIVE_RANGE_SPECS[key];
        const domainMin = finite(container.dataset.domainMin, spec.min);
        const domainMax = finite(container.dataset.domainMax, spec.max);
        const inputMin = key === "clearance" ? spec.min : domainMin;
        lo = clamp(lo, inputMin, domainMax, inputMin);
        hi = clamp(hi, inputMin, domainMax, domainMax);
        if (source === minText || source === minRange) { if (lo > hi) hi = lo; }
        else if (hi < lo) lo = hi;
        paintIntuitiveRange(container, [lo, hi]);
        if (commitChange) apply();
      };
      [minText, maxText].forEach(input => {
        input.addEventListener("input", () => sync(input));
        const commitText = () => {
          const currentText = `${minText.value}\u0000${maxText.value}`;
          if (currentText === lastCommittedText) return;
          sync(input, true);
          lastCommittedText = `${minText.value}\u0000${maxText.value}`;
        };
        input.addEventListener("change", commitText);
        input.addEventListener("keydown", event => {
          if (event.key !== "Enter") return;
          event.preventDefault();
          commitText();
          input.blur();
        });
      });
      [minRange, maxRange].forEach(input => {
        input.addEventListener("input", () => sync(input));
        input.addEventListener("change", () => sync(input, true));
      });
    });
  }

  function applyManualShot(node) {
    let controls = Object.fromEntries([...els.inspectorContent.querySelectorAll("[data-manual-range]")]
      .map(container => [container.dataset.manualRange, intuitiveRangeValues(container)]));
    const prediction = predictTrajectory(node.params, null, trajectoryOptionsForNode(node));
    const cloud = shotEnvelopeCloud(node, controls);
    const feasiblePoints = cloud.filter(point => Object.keys(controls).every(key =>
      intervalContains(key, point[key], controls[key])));
    if (!feasiblePoints.length) {
      manualFeedbackByNodeId.set(node.id, '<strong class="trajectory-miss">No valid shot exists inside all four launch intervals.</strong>');
      const output = $("manualShotFeedback");
      if (output) { output.hidden = false; output.innerHTML = manualFeedbackByNodeId.get(node.id); }
      return;
    }
    const constrainedPoints = feasiblePoints;
    const centers = Object.fromEntries(Object.entries(controls).map(([key, range]) => [key, (range[0] + range[1]) / 2]));
    const spans = Object.fromEntries(Object.entries(controls).map(([key, range]) => [key, Math.max(INTUITIVE_RANGE_SPECS[key].step, range[1] - range[0])]));
    const roundedCandidate = point => {
      const params = {
        speedMps: rounded(point.params.speedMps, 2),
        spinRps: rounded(point.params.spinRps, 1),
        elevationDeg: rounded(point.params.elevationDeg, 1),
        aimDeg: rounded(point.params.aimDeg, 1),
      };
      const projected = novaFeasiblePrediction(params, null, trajectoryOptionsForNode(node));
      const valid = receiverPredictionValid(node, projected);
      return valid ? { ...point, params, projected } : null;
    };
    const roundedPoints = constrainedPoints.map(roundedCandidate).filter(Boolean);
    const candidates = roundedPoints.length ? roundedPoints : constrainedPoints;
    const nominal = candidates.reduce((best, point) => {
      const score = Object.keys(controls).reduce((sum, key) => sum + ((point[key] - centers[key]) / spans[key]) ** 2, 0);
      return !best || score < best.score ? { point, score } : best;
    }, null).point;
    const params = roundedPoints.length ? nominal.params : { ...nominal.params };
    const nominalPrediction = nominal.projected || novaFeasiblePrediction(params, null, trajectoryOptionsForNode(node));
    const base = node.variation?.enabled
      ? ShotVariation.normalizeVariation(node.variation, node.params, prediction.net?.clearanceM)
      : defaultIntuitiveVariation(node);
    node.params = params;
    node.variation = ShotVariation.normalizeVariation({
      ...base,
      enabled: true,
      mode: "launch",
      speed: { minMps: controls.speed[0], maxMps: controls.speed[1] },
      spin: { minRps: controls.spin[0], maxRps: controls.spin[1] },
      launch: {
        minElevationDeg: controls.elevation[0], maxElevationDeg: controls.elevation[1],
        minAimDeg: controls.aim[0], maxAimDeg: controls.aim[1],
      },
    }, params, nominalPrediction?.net?.clearanceM ?? prediction.net?.clearanceM);
    shotVariationCache.clear();
    const profile = profileShotVariation(node, 24);
    if (!profile.ok) manualFeedbackByNodeId.set(node.id, '<strong class="trajectory-miss">No valid shot exists inside all four launch intervals.</strong>');
    else manualFeedbackByNodeId.delete(node.id);
    saveLibrary();
    renderInspectorWithoutJumping();
    renderGraph();
    renderValidation();
  }

  function bindManualShotInspector(node) {
    bindIntervalControls("[data-manual-range]", () => applyManualShot(node));
  }

  function bindRandomInspector(drill, node) {
    $("randomAddBtn")?.addEventListener("click", () => {
      const target = $("randomAddTarget")?.value;
      if (!target) return;
      drill.edges.push({ id: makeId("edge"), source: node.id, sourceSlot: "branch", target, weight: 1, delaySeconds: 0, timingMode: "adaptive", autoSpeedPct: 100 });
      commit({ message: "Weighted path added" });
    });
  }

  function bindDrillNodeInspector(drill, node) {
    $("referencedDrillField")?.addEventListener("change", event => {
      node.referencedDrillId = event.target.value || null;
      commit();
    });
  }

  function bindCounterInspector(drill, node) {
    bindNumberField("counterStartField", value => {
      const offset = Number(repeatsPreviousStep(drill, node));
      node.startCount = Math.round(clamp(value, offset, 100000 + offset, offset)) - offset;
    });
    els.inspectorContent.querySelectorAll("[data-clear-node]").forEach(input => input.addEventListener("change", () => {
      const id = input.dataset.clearNode;
      if (input.checked && !node.clearOnNodeIds.includes(id)) node.clearOnNodeIds.push(id);
      if (!input.checked) node.clearOnNodeIds = node.clearOnNodeIds.filter(item => item !== id);
      commit({ render: false });
    }));
  }

  function availableOutputSlot(drill, source, ignoredEdgeId = null) {
    if (!source) return null;
    if (source.type === "random") return "branch";
    const slots = source.type === "counter" ? ["B", "A"] : ["next"];
    return slots.find(slot => !drill.edges.some(edge => edge.id !== ignoredEdgeId && edge.source === source.id && edge.sourceSlot === slot)) || null;
  }

  function bindConnectionRows(drill) {
    els.inspectorContent.querySelectorAll(".drill-start-node-field").forEach(select => select.addEventListener("change", () => {
      drill.startNodeId = select.value || drill.nodes[0]?.id || null;
      commit({ message: "Drill start updated" });
    }));

    els.inspectorContent.querySelectorAll(".incoming-source-field").forEach(select => select.addEventListener("change", () => {
      const edge = getEdge(drill, select.dataset.edgeId);
      const source = getNode(drill, select.value);
      if (!edge || !source) return;
      const slot = source.id === edge.source ? edge.sourceSlot : availableOutputSlot(drill, source, edge.id);
      if (!slot) {
        toast(`“${source.label}” has no unused output. Change its output first.`);
        renderInspector();
        return;
      }
      edge.source = source.id;
      edge.sourceSlot = slot;
      commit({ message: "Previous node updated" });
    }));

    els.inspectorContent.querySelectorAll(".add-incoming-button").forEach(button => button.addEventListener("click", () => {
      const container = button.closest(".node-input-section");
      const source = getNode(drill, container?.querySelector(".add-incoming-source-field")?.value);
      const targetId = selection?.kind === "node" ? selection.id : null;
      if (!source || !targetId) return;
      const slot = availableOutputSlot(drill, source);
      if (!slot) {
        toast(`“${source.label}” has no unused output. Change its output first.`);
        return;
      }
      drill.edges.push({ id: makeId("edge"), source: source.id, sourceSlot: slot, target: targetId, weight: 1, delaySeconds: 0, timingMode: "adaptive", autoSpeedPct: 100 });
      commit({ message: "Input path added" });
    }));

    els.inspectorContent.querySelectorAll(".edge-target-field").forEach(select => select.addEventListener("change", () => {
      const edgeId = select.dataset.edgeId;
      let edge = edgeId ? getEdge(drill, edgeId) : null;
      const target = select.value || null;
      if (!target) {
        if (edge) drill.edges = drill.edges.filter(item => item.id !== edge.id);
        selection = selection?.kind === "edge" ? null : selection;
        commit({ message: "Path removed; reaching this output ends the set" });
        return;
      }
      if (!edge) {
        edge = {
          id: makeId("edge"),
          source: select.dataset.sourceId,
          sourceSlot: select.dataset.slot || "next",
          target,
          weight: 1,
          delaySeconds: 0,
          timingMode: "adaptive",
          autoSpeedPct: 100,
        };
        drill.edges.push(edge);
      } else {
        edge.target = target;
      }
      commit();
    }));


    els.inspectorContent.querySelectorAll(".edge-weight-field").forEach(input => input.addEventListener("change", () => {
      const edge = getEdge(drill, input.dataset.edgeId);
      if (!edge) return;
      edge.weight = clamp(input.value, .01, 100000, 1);
      commit();
    }));

    els.inspectorContent.querySelectorAll("[data-remove-edge]").forEach(button => button.addEventListener("click", () => {
      const edgeId = button.dataset.removeEdge;
      if (!edgeId) return;
      drill.edges = drill.edges.filter(edge => edge.id !== edgeId);
      if (selection?.kind === "edge" && selection.id === edgeId) selection = null;
      commit({ message: "Path removed" });
    }));
  }

  function renderEdgeInspector(drill, edge) {
    const source = getNode(drill, edge.source);
    const target = getNode(drill, edge.target);
    els.inspectorContent.innerHTML = `
      <div class="inspector-heading"><div><h2>Connection</h2><p class="inspector-subtitle">${escapeHtml(source?.label || "Missing")} → ${escapeHtml(target?.label || "Missing")}</p></div></div>
      ${source?.type === "counter" ? `<div class="counter-state-card">Repeater output: ${edge.sourceSlot === "A" ? "Repeat" : "Finish"}</div>` : ""}
      <label class="field"><span>Target node</span><select id="edgeInspectorTarget">${nodeOptions(drill, edge.target, false)}</select></label>
      ${source?.type === "random" ? `<label class="field"><span>Relative weight</span><input id="edgeInspectorWeight" type="number" min=".01" max="100000" step=".01" value="${edge.weight}"></label>` : ""}
      <div class="landing-card"><strong>Edge timing</strong><br>${source?.type === "counter" ? "The default repeater output carries the incoming timing to the next ball. A custom timing setting replaces that interval." : "Adaptive uses the exact varied balls and active player model. Manual keeps a constant feed interval. Long delays are safely split across controller and robot timing."}</div>
      <label class="field"><span>Delay model</span><select id="edgeInspectorTimingMode"><option value="adaptive"${edge.timingMode === "adaptive" ? " selected" : ""}>Adaptive Auto</option><option value="manual"${edge.timingMode !== "adaptive" ? " selected" : ""}>Manual</option></select></label>
      <label id="edgeInspectorManualField" class="field"${edge.timingMode === "adaptive" ? " hidden" : ""}><span>Manual delay</span><span class="input-with-unit"><input id="edgeInspectorDelay" type="number" min="0" max="3600" step=".05" value="${edge.delaySeconds}"><small>s</small></span></label>
      <label id="edgeInspectorAutoField" class="field"${edge.timingMode === "adaptive" ? "" : " hidden"}><span>Timing speed</span><span class="input-with-unit"><input id="edgeInspectorAutoSpeed" type="number" min="50" max="200" step="5" value="${clamp(edge.autoSpeedPct,50,200,100)}"><small>%</small></span><small>One simple adjustment: higher is faster. Current estimate ${edgeTimingLabel(drill, edge)}.</small></label>
      <button id="edgeInspectorRemove" class="button wide danger" type="button">Remove connection</button>
    `;
    $("edgeInspectorTarget")?.addEventListener("change", event => { edge.target = event.target.value; commit(); });
    $("edgeInspectorWeight")?.addEventListener("change", event => { edge.weight = clamp(event.target.value, .01, 100000, 1); commit(); });
    $("edgeInspectorDelay")?.addEventListener("change", event => { edge.delaySeconds = clamp(event.target.value, 0, 3600, 0); commit(); });
    $("edgeInspectorAutoSpeed")?.addEventListener("change", event => { edge.autoSpeedPct = clamp(event.target.value, 50, 200, 100); commit(); });
    $("edgeInspectorTimingMode")?.addEventListener("change", event => {
      edge.timingMode = event.target.value === "manual" ? "manual" : "adaptive";
      if (!Number.isFinite(Number(edge.autoSpeedPct))) edge.autoSpeedPct = 100;
      if (edge.timingMode === "manual" && !(finite(edge.delaySeconds, 0) > 0)) edge.delaySeconds = 1;
      commit();
    });
    $("edgeInspectorRemove")?.addEventListener("click", () => {
      drill.edges = drill.edges.filter(item => item.id !== edge.id);
      selection = null;
      commit({ message: "Connection removed" });
    });
  }

  function bindNumberField(id, setter) {
    $(id)?.addEventListener("change", event => {
      setter(event.target.value);
      commit();
    });
  }

  function typeDefaultName(type) {
    return type === "shot" ? "Shot" : type === "serve" ? "Serve" : type === "random" ? "Weighted random" : type === "drill" ? "Sub-drill" : "Repeater";
  }

  function validateDrill(drill) {
    const errors = [];
    const warnings = [];
    const trajectoryWarnings = [];
    if (!drill.nodes.length) errors.push("The drill has no nodes.");
    if (!getNode(drill, drill.startNodeId)) errors.push("Choose a valid start node.");

    const seenShotNames = new Set();
    for (const node of drill.nodes) {
      if (isBallNode(node)) {
        const key = node.label.toLowerCase();
        if (seenShotNames.has(key)) errors.push(`Ball name “${node.label}” is not unique.`);
        seenShotNames.add(key);
        if (outgoing(drill, node.id).length > 1) errors.push(`“${node.label}” may have only one outgoing path.`);
        const warning = trajectoryPlanWarning(node.label, predictTrajectory(node.params, null, trajectoryOptionsForNode(node)));
        if (warning) {
          const message = warning.replace(" The shot will still be sent.", "");
          warnings.push(message);
          trajectoryWarnings.push(message);
        }
      }
      if (node.type === "drill") {
        if (!node.referencedDrillId) errors.push(`“${node.label}” does not reference a drill.`);
        if (node.referencedDrillId === drill.id) errors.push(`“${node.label}” directly references its own drill.`);
        if (outgoing(drill, node.id).length > 1) errors.push(`“${node.label}” may have only one outgoing path.`);
      }
      if (node.type === "random" && outgoing(drill, node.id).some(edge => !(edge.weight > 0))) {
        errors.push(`“${node.label}” has a non-positive weight.`);
      }
      if (node.type === "counter") {
        for (const slot of ["A", "B"]) {
          if (drill.edges.filter(edge => edge.source === node.id && edge.sourceSlot === slot).length > 1) {
            errors.push(`“${node.label}” has more than one ${slot === "A" ? "Repeat" : "Finish"} path.`);
          }
        }
      }
    }

    const recursion = findDrillRecursion(drill.id, [], new Set());
    if (recursion) errors.push(`Sub-drill recursion detected: ${recursion.map(id => getDrill(id)?.name || id).join(" → ")}`);

    const reachable = new Set();
    const stack = drill.startNodeId ? [drill.startNodeId] : [];
    while (stack.length) {
      const id = stack.pop();
      if (reachable.has(id)) continue;
      reachable.add(id);
      outgoing(drill, id).forEach(edge => stack.push(edge.target));
    }
    drill.nodes.filter(node => !reachable.has(node.id)).forEach(node => warnings.push(`“${node.label}” is unreachable.`));

    const reachableTerminal = drill.nodes.some(node => reachable.has(node.id) && endsAtImplicitEnd(drill, node));
    if (drill.nodes.length && !reachableTerminal) errors.push("At least one reachable path must finish at END.");

    return { valid: errors.length === 0, errors, warnings, trajectoryWarnings, messages: [...errors, ...warnings] };
  }

  function findDrillRecursion(drillId, stack, visiting) {
    if (visiting.has(drillId)) {
      const start = stack.indexOf(drillId);
      return [...stack.slice(start), drillId];
    }
    const drill = getDrill(drillId);
    if (!drill) return null;
    visiting.add(drillId);
    stack.push(drillId);
    for (const node of drill.nodes.filter(n => n.type === "drill" && n.referencedDrillId)) {
      const found = findDrillRecursion(node.referencedDrillId, stack, visiting);
      if (found) return found;
    }
    stack.pop();
    visiting.delete(drillId);
    return null;
  }

  function renderValidation() {
    const drill = activeDrill();
    const result = drill ? validateDrill(drill) : { valid: false, errors: ["No drill."], warnings: [], messages: ["No drill."] };
    els.statusBadge.className = `status-badge ${result.valid ? "valid" : "invalid"}`;
    els.statusBadge.textContent = result.valid ? "Valid structure" : `${result.errors.length} error${result.errors.length === 1 ? "" : "s"}`;
    els.validationList.replaceChildren();
    const rows = result.messages.length ? result.messages.slice(0, 8) : ["A missing outgoing path ends a set.", "Cycles are allowed; Repeaters can make them finite."];
    for (const message of rows) {
      const li = document.createElement("li");
      li.textContent = message;
      els.validationList.appendChild(li);
    }
  }

  function spinWords(spin) {
    if (Math.abs(spin) < .05) return "0 rps · no spin";
    return `${fmt(Math.abs(spin),1)} rps · ${spin < 0 ? "underspin" : "topspin"}`;
  }

  function signed(value, digits = 1) {
    const number = finite(value, 0);
    if (Math.abs(number) < Math.pow(10, -digits) / 2) return fmt(0, digits);
    return `${number > 0 ? "+" : ""}${fmt(number, digits)}`;
  }

  function estimatedNovaSettings(params, calibration = library.calibration) {
    const nova = calibration.nova;
    const speedModel = LaunchModel.sanitizeLinearModel(nova.speedModel);
    const requestedRaw = LaunchModel.rawFromExitSpeed(params.speedMps, speedModel);
    const baseRaw = LaunchModel.clampRawToHardware(requestedRaw);
    const speedLevel = LaunchModel.levelFromRaw(baseRaw, nova);
    const cap = LaunchModel.spinCapacityAtLevel(speedLevel, nova.spinsightCurve);
    const maxSpinSetting = cap.maxSpinSetting;
    const maxSpinRps = cap.maxSpinRps;
    const requestedSpinRps = Math.abs(params.spinRps);
    const spinLevel = LaunchModel.spinSettingFromRps(speedLevel, params.spinRps, { clampToMeasuredCapacity: true, curve: nova.spinsightCurve });
    const spinLimited = requestedSpinRps > maxSpinRps + .05;
    const delta = nova.rawDeltaPerSpinLevel * spinLevel;
    const swapped = calibration.rotationType >= 4;
    const desiredWheelA = swapped ? baseRaw - delta : baseRaw + delta;
    const desiredWheelB = swapped ? baseRaw + delta : baseRaw - delta;
    const wheelA = Math.floor(clamp(desiredWheelA, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, NOVA_LIMITS.wheelRawMin));
    const wheelB = Math.floor(clamp(desiredWheelB, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, NOVA_LIMITS.wheelRawMin));
    const baseRawLimited = Math.abs(baseRaw - requestedRaw) > .01;
    const wheelRawLimited = Math.abs(wheelA - desiredWheelA) > 1.01 || Math.abs(wheelB - desiredWheelB) > 1.01;
    const hardwareLimited = baseRawLimited || wheelRawLimited;
    const speedExtrapolated = !LaunchModel.isRawCalibrated(requestedRaw, speedModel);
    const modeledBaseRaw = (wheelA + wheelB) / 2;
    const modeledExitSpeedMps = LaunchModel.exitSpeedFromRaw(modeledBaseRaw, speedModel);
    const modeledSpinRps = LaunchModel.spinRpsFromRawWheels(swapped ? wheelB : wheelA, swapped ? wheelA : wheelB, nova);
    const desiredUpDown = nova.upDownAtZeroDeg + nova.upDownPerDegree * params.elevationDeg;
    const upDownLimited = desiredUpDown < -50 - 1e-6 || desiredUpDown > 100 + 1e-6;
    const upDown = Math.round(clamp(desiredUpDown, -50, 100, 0));
    const desiredPlacement = params.aimDeg / nova.yawDegreesPerPlacement;
    const placementLimited = desiredPlacement < -10 - 1e-6 || desiredPlacement > 10 + 1e-6;
    const placement = clamp(desiredPlacement, -10, 10, 0);
    const pitchFirmwareLimited = params.elevationDeg < NOVA_LIMITS.pitchDegMin - 1e-6 || params.elevationDeg > NOVA_LIMITS.pitchDegMax + 1e-6;
    const yawFirmwareLimited = params.aimDeg < NOVA_LIMITS.yawDegMin - 1e-6 || params.aimDeg > NOVA_LIMITS.yawDegMax + 1e-6;
    const actuatorLimited = upDownLimited || placementLimited || pitchFirmwareLimited || yawFirmwareLimited;
    const representable = !(spinLimited || baseRawLimited || wheelRawLimited || actuatorLimited);
    return { wheelA, wheelB, upDown, placement, speedLevel, spinLevel, maxSpinSetting, maxSpinRps,
      limited: spinLimited, spinLimited, speedExtrapolated, hardwareLimited, baseRawLimited, wheelRawLimited,
      desiredUpDown, desiredPlacement, upDownLimited, placementLimited, pitchFirmwareLimited, yawFirmwareLimited,
      actuatorLimited, representable,
      requestedRaw, baseRaw, modeledBaseRaw, modeledExitSpeedMps, modeledSpinRps,
      calibratedRange: LaunchModel.calibratedSpeedRange(speedModel) };
  }

  function novaFeasibleBounds(calibration = library.calibration) {
    const nova = calibration.nova;
    const speed = LaunchModel.hardwareSpeedRange(nova.speedModel);
    let elevationMin = NOVA_LIMITS.pitchDegMin;
    let elevationMax = NOVA_LIMITS.pitchDegMax;
    const slope = finite(nova.upDownPerDegree, 0);
    if (Math.abs(slope) > 1e-9) {
      const a = (-50 - finite(nova.upDownAtZeroDeg, 10)) / slope;
      const b = (100 - finite(nova.upDownAtZeroDeg, 10)) / slope;
      elevationMin = Math.max(elevationMin, Math.min(a, b));
      elevationMax = Math.min(elevationMax, Math.max(a, b));
    }
    const calibratedAim = Math.abs(finite(nova.yawDegreesPerPlacement, 2.2)) * 10;
    const aimMax = Math.min(NOVA_LIMITS.yawDegMax, calibratedAim);
    const aimMin = Math.max(NOVA_LIMITS.yawDegMin, -calibratedAim);
    const maxSpinRps = Math.max(0, ...LaunchModel.normalizeSpinCurve(nova.spinsightCurve).map(point => point.maxSpinRps));
    return {
      speed: [Math.max(1, speed.minMps), Math.min(20, speed.maxMps)],
      spin: [-maxSpinRps, maxSpinRps],
      elevation: [elevationMin, elevationMax],
      aim: [aimMin, aimMax],
    };
  }

  function novaFeasiblePrediction(params, calibration = null, options = {}) {
    const c = calibration || library.calibration;
    const estimate = estimatedNovaSettings(params, c);
    if (!estimate.representable) return null;
    const effectiveParams = {
      ...params,
      speedMps: estimate.modeledExitSpeedMps,
      spinRps: estimate.modeledSpinRps,
    };
    const prediction = predictTrajectory(effectiveParams, calibration, options);
    prediction.hardwareRepresentable = true;
    prediction.requestedParams = { ...params };
    prediction.effectiveParams = effectiveParams;
    prediction.novaEstimate = estimate;
    return prediction;
  }

  function novaRepresentationMessage(params, calibration = library.calibration) {
    const estimate = estimatedNovaSettings(params, calibration);
    if (estimate.pitchFirmwareLimited || estimate.upDownLimited) return "Elevation is outside Nova's representable range.";
    if (estimate.yawFirmwareLimited || estimate.placementLimited) return "Aim is outside Nova's representable range.";
    if (estimate.baseRawLimited) return "Speed is outside Nova's wheel range.";
    if (estimate.spinLimited || estimate.wheelRawLimited) return "This speed and spin combination is outside Nova's coupled wheel envelope.";
    return "The command is outside Nova's representable range.";
  }
  function novaEstimateHtml(params) {
    const estimate = estimatedNovaSettings(params);
    const warnings = [];
    if (estimate.speedExtrapolated && estimate.calibratedRange) warnings.push(`Speed uses linear extrapolation outside the measured calibration range (${fmt(estimate.calibratedRange.minMps,1)}–${fmt(estimate.calibratedRange.maxMps,1)} m/s).`);
    if (estimate.baseRawLimited) warnings.push(`Requested speed requires a base raw input outside ${NOVA_LIMITS.wheelRawMin}…${NOVA_LIMITS.wheelRawMax}; the base command is clipped at the hardware boundary.`);
    if (estimate.wheelRawLimited) warnings.push(`The requested spin differential pushes an individual wheel outside ${NOVA_LIMITS.wheelRawMin}…${NOVA_LIMITS.wheelRawMax} raw; individual wheel commands are clipped and the displayed modeled speed/spin reflect the clipped commands.`);
    if (estimate.limited) warnings.push(`Requested spin exceeds the Spinsight-derived capability at this speed (${fmt(estimate.maxSpinRps,1)} rps maximum); the spin command is clamped.`);
    return `<div class="nova-estimate">
      <span>Estimated Nova settings</span>
      <dl>
        <div><dt>Wheel A</dt><dd>${estimate.wheelA}</dd></div>
        <div><dt>Wheel B</dt><dd>${estimate.wheelB}</dd></div>
        <div><dt>Modeled exit speed</dt><dd>${fmt(estimate.modeledExitSpeedMps,2)} m/s</dd></div>
        <div><dt>Modeled rotation</dt><dd>${signed(estimate.modeledSpinRps,1)} rps</dd></div>
        <div><dt>Speed setting</dt><dd>${fmt(estimate.speedLevel,2)}</dd></div>
        <div><dt>Spin setting</dt><dd>${signed(estimate.spinLevel,2)}</dd></div>
        <div><dt>Up/down</dt><dd>${signed(estimate.upDown,0)}</dd></div>
        <div><dt>Placement</dt><dd>${signed(estimate.placement,2)}</dd></div>
      </dl>
      <p>${warnings.length ? warnings.join(" ") : `Exit speed is one affine raw-wheel-input model (intercept + slope × raw). Spinsight data are used only for speed-dependent spin capacity.`}</p>
    </div>`;
  }
  function airProperties(calibration = library.calibration) {
    return BallTrajectoryModel.airProperties(calibration);
  }

  function interpolatePiecewise(x, xs, ys) {
    if (x <= xs[0]) return ys[0];
    if (x >= xs.at(-1)) return ys.at(-1);
    for (let index = 1; index < xs.length; index += 1) {
      if (x <= xs[index]) {
        const ratio = (x - xs[index - 1]) / (xs[index] - xs[index - 1] || 1);
        return ys[index - 1] + ratio * (ys[index] - ys[index - 1]);
      }
    }
    return ys.at(-1);
  }

  function dragCoefficientAt(speed, omegaMagnitude, calibration = library.calibration) {
    return BallTrajectoryModel.dragCoefficientAt(speed, omegaMagnitude, calibration);
  }

  function magnusRowValue(row, omegaMagnitude) {
    const value = omegaMagnitude <= row.omegaBreak
      ? row.m * omegaMagnitude + row.s
      : row.a * omegaMagnitude * omegaMagnitude + row.b * omegaMagnitude + row.c;
    return Math.max(0, value);
  }

  function magnusCoefficientAt(speed, omegaMagnitude, calibration = library.calibration) {
    return BallTrajectoryModel.magnusCoefficientAt(speed, omegaMagnitude, calibration);
  }

  function aerodynamicState(velocity, omega, calibration = library.calibration) {
    return BallTrajectoryModel.aerodynamicState(velocity, omega, calibration);
  }

  function flightAcceleration(velocity, omega, calibration = library.calibration) {
    return BallTrajectoryModel.flightAcceleration(velocity, omega, calibration);
  }

  function rk4FlightStep(position, velocity, omega, dt, calibration) {
    return BallTrajectoryModel.rk4FlightStep(position, velocity, omega, dt, calibration);
  }

  function interpolateVector(a, b, ratio) {
    return {
      x: a.x + ratio * (b.x - a.x),
      y: a.y + ratio * (b.y - a.y),
      z: a.z + ratio * (b.z - a.z),
    };
  }

  function postBounceBoundaryRatio(previous, current, table, marginM = .5) {
    const limits = [
      ["x", -marginM], ["x", table.length + marginM],
      ["y", -table.width / 2 - marginM], ["y", table.width / 2 + marginM],
    ];
    let ratio = 1;
    for (const [axis, limit] of limits) {
      const before = previous[axis];
      const after = current[axis];
      if ((before - limit) * (after - limit) <= 0 && before !== after) {
        const candidate = (limit - before) / (after - before);
        if (candidate > 1e-9 && candidate < ratio) ratio = candidate;
      }
    }
    return ratio;
  }

  function simulatePostBounce(landing, impactVelocity, incomingOmega, calibration, { trackNet = false } = {}) {
    const table = calibration.table;
    const netX = table.length / 2;
    const ballRadius = calibration.physics.ballDiameterM / 2;
    const contact = TableBounce.applyTableBounce(impactVelocity, incomingOmega, ballRadius);
    let position = { x: landing.x, y: landing.y, z: ballRadius };
    let velocity = contact.velocity;
    const omega = contact.omega;
    let elapsed = 0;
    let step = 0;
    let secondBounce = null;
    let clipped = false;
    let net = { crossed: false, hit: false, z: null, y: null, clearanceM: null };
    const points = [{ ...position, t: landing.t }];
    const sampleEvery = Math.max(1, Math.round(.018 / calibration.timeStep));

    while (elapsed < calibration.maxFlightTime && !secondBounce && !clipped) {
      const previous = { ...position };
      const previousVelocity = { ...velocity };
      const advanced = rk4FlightStep(position, velocity, omega, calibration.timeStep, calibration);
      position = advanced.position;
      velocity = advanced.velocity;
      elapsed += calibration.timeStep;
      step += 1;

      if (trackNet && !net.crossed && crossedPlane(previous.x, position.x, netX)) {
        const ratio = (netX - previous.x) / (position.x - previous.x || 1);
        const crossing = interpolateVector(previous, position, ratio);
        const clearanceM = crossing.z - ballRadius - table.netHeight;
        net = {
          crossed: true,
          hit: Math.abs(crossing.y) <= table.width / 2 + ballRadius && clearanceM < 0,
          z: crossing.z,
          y: crossing.y,
          clearanceM,
        };
        if (net.hit) {
          points.push({ ...crossing, x: netX, t: landing.t + elapsed - calibration.timeStep + ratio * calibration.timeStep });
          break;
        }
      }

      const boundaryRatio = postBounceBoundaryRatio(previous, position, table, .5);
      const outside = position.x < -.5 || position.x > table.length + .5
        || position.y < -table.width / 2 - .5 || position.y > table.width / 2 + .5;
      if (outside) {
        const endpoint = interpolateVector(previous, position, boundaryRatio);
        points.push({ ...endpoint, t: landing.t + elapsed - calibration.timeStep + boundaryRatio * calibration.timeStep });
        clipped = true;
        break;
      }

      if (previous.z > ballRadius && position.z <= ballRadius && position.z < previous.z) {
        const ratio = (previous.z - ballRadius) / (previous.z - position.z || 1);
        secondBounce = {
          ...interpolateVector(previous, position, ratio),
          z: ballRadius,
          t: landing.t + elapsed - calibration.timeStep + ratio * calibration.timeStep,
          impactVelocity: interpolateVector(previousVelocity, velocity, ratio),
        };
      }
      if (step % sampleEvery === 0 || secondBounce) points.push(secondBounce ? { ...secondBounce } : { ...position, t: landing.t + elapsed });
      if (position.z < -1.2) break;
    }

    return { points, secondBounce, clipped, contact, net, omega };
  }

  function trajectoryOptionsForNode(node, includePostBounce = false) {
    const serve = node?.type === "serve";
    return { serve, includePostBounce: includePostBounce || serve };
  }

  function predictTrajectory(params, calibration = null, options = {}) {
    const baseCalibration = calibration || library.calibration;
    const c = calibration ? baseCalibration : { ...baseCalibration, pose: { ...drillPose(activeDrill()) } };
    const table = c.table;
    const netX = table.length / 2;
    const ballRadius = c.physics.ballDiameterM / 2;
    if (!RobotGeometry) throw new Error("Robot geometry module did not load.");
    const groundPlacement = c.pose?.placement === "floor" || c.pose?.placement === "other" || c.placementMode === "ground";
    const installation = {
      baseX: c.pose.x,
      baseY: c.pose.y,
      baseYawDeg: c.pose.yawDeg,
      basePitchDeg: finite(c.pose.pitchDeg, 0),
      baseRollDeg: finite(c.pose.rollDeg, 0),
      aimDeg: params.aimDeg,
      elevationDeg: params.elevationDeg,
      supportZ: finite(c.pose.z, c.placementMode === "ground" ? -c.tableHeight : 0),
    };
    let position = RobotGeometry.releasePoint(installation);
    const launchFrame = RobotGeometry.launchFrame(installation);
    let velocity = {
      x: params.speedMps * launchFrame.forward.x,
      y: params.speedMps * launchFrame.forward.y,
      z: params.speedMps * launchFrame.forward.z,
    };
    const omegaMagnitude = params.spinRps * Math.PI * 2;
    const omega = {
      x: launchFrame.spinAxis.x * omegaMagnitude,
      y: launchFrame.spinAxis.y * omegaMagnitude,
      z: launchFrame.spinAxis.z * omegaMagnitude,
    };
    const initialAero = aerodynamicState(velocity, omega, c);
    const points = [{ ...position, t: 0 }];
    let landing = null;
    let net = { crossed: false, hit: false, z: null, y: null, clearanceM: null };
    let t = 0;
    let step = 0;
    let impactVelocity = null;
    const sampleEvery = Math.max(1, Math.round(.018 / c.timeStep));
    let groundEdgeBlocked = false;

    while (t < c.maxFlightTime && !landing) {
      const previous = { ...position };
      const previousVelocity = { ...velocity };
      const advanced = rk4FlightStep(position, velocity, omega, c.timeStep, c);
      position = advanced.position;
      velocity = advanced.velocity;
      t += c.timeStep;
      step += 1;

      if (!net.crossed && crossedPlane(previous.x, position.x, netX)) {
        const ratio = (netX - previous.x) / (position.x - previous.x || 1);
        const z = previous.z + ratio * (position.z - previous.z);
        const y = previous.y + ratio * (position.y - previous.y);
        const clearanceM = z - ballRadius - table.netHeight;
        net = {
          crossed: true,
          hit: Math.abs(y) <= table.width / 2 + ballRadius && clearanceM < 0,
          z,
          y,
          clearanceM,
        };
      }

      if (groundPlacement && !groundEdgeBlocked && previous.x < 0 && position.x >= 0) {
        const ratio = (0 - previous.x) / (position.x - previous.x || 1);
        const edgeZ = previous.z + ratio * (position.z - previous.z);
        if (edgeZ < ballRadius) {
          groundEdgeBlocked = true;
          break;
        }
      }

      if (groundPlacement && position.x < 0) {
        const floorContactZ = -c.tableHeight + ballRadius;
        if (previous.z > floorContactZ && position.z <= floorContactZ && position.z < previous.z) break;
      }

      if (previous.z > ballRadius && position.z <= ballRadius) {
        const ratio = (previous.z - ballRadius) / (previous.z - position.z || 1);
        const landingX = previous.x + ratio * (position.x - previous.x);
        if (!groundPlacement || landingX >= 0) {
          landing = {
            x: landingX,
            y: previous.y + ratio * (position.y - previous.y),
            z: ballRadius,
            t: t - c.timeStep + ratio * c.timeStep,
          };
          impactVelocity = interpolateVector(previousVelocity, velocity, ratio);
        }
      }

      if (step % sampleEvery === 0 && !landing) points.push({ ...position, t });
      if (position.z < -1.2 || Math.abs(position.x) > 15 || Math.abs(position.y) > 10) break;
    }

    if (landing) points.push({ ...landing });
    const onTable = Boolean(
      landing
      && landing.x >= 0
      && landing.x <= table.length
      && Math.abs(landing.y) <= table.width / 2
    );
    let status = "unknown";
    if (groundEdgeBlocked) status = "edge";
    else if (net.hit) status = "net";
    else if (onTable) status = "table";
    else if (landing) status = "miss";
    const postBounce = (options.includePostBounce || options.serve) && status === "table" && impactVelocity
      ? simulatePostBounce(landing, impactVelocity, omega, c, { trackNet: Boolean(options.serve) })
      : null;
    const firstFlightNet = net;
    if (options.serve) net = postBounce?.net || { crossed: false, hit: false, z: null, y: null, clearanceM: null };
    const firstBounceValid = Boolean(onTable && landing.x < netX);
    const netValid = Boolean(firstBounceValid && !firstFlightNet.crossed && net.crossed && !net.hit);
    const secondBounceValid = Boolean(
      postBounce?.secondBounce
      && postBounce.secondBounce.x >= netX
      && postBounce.secondBounce.x <= table.length
      && Math.abs(postBounce.secondBounce.y) <= table.width / 2
    );
    const thirdArc = options.serve && secondBounceValid
      ? simulatePostBounce(postBounce.secondBounce, postBounce.secondBounce.impactVelocity, postBounce.omega, c)
      : null;
    const receiverSecondBounceValid = Boolean(
      thirdArc?.secondBounce
      && thirdArc.secondBounce.x >= netX
      && thirdArc.secondBounce.x <= table.length
      && Math.abs(thirdArc.secondBounce.y) <= table.width / 2
    );
    const serve = options.serve ? {
      valid: firstBounceValid && netValid && secondBounceValid,
      firstBounceValid,
      netValid,
      secondBounceValid,
      receiverSecondBounceValid,
      firstFlightCrossedNet: firstFlightNet.crossed,
    } : null;
    const finalAero = aerodynamicState(velocity, omega, c);
    return {
      points,
      postBouncePoints: postBounce?.points || [],
      secondBounce: postBounce?.secondBounce || null,
      postBounceClipped: Boolean(postBounce?.clipped),
      thirdArcPoints: thirdArc?.points || [],
      thirdBounce: thirdArc?.secondBounce || null,
      thirdArcClipped: Boolean(thirdArc?.clipped),
      landing,
      onTable,
      status,
      net,
      serve,
      table,
      ballRadius,
      diagnostics: {
        initial: initialAero,
        final: finalAero,
        massKg: c.physics.ballMassKg,
        diameterM: c.physics.ballDiameterM,
        bounce: postBounce ? {
          restitution: postBounce.contact.restitution,
          alpha: postBounce.contact.alpha,
          contactMode: postBounce.contact.contactMode,
        } : null,
      },
    };
  }

  function crossedPlane(a, b, plane) {
    return (a <= plane && b >= plane) || (a >= plane && b <= plane);
  }

  function clearanceHtml(prediction) {
    if (!prediction.net.crossed || prediction.net.clearanceM == null) return `<span class="trajectory-warning">Net not crossed</span>`;
    const cm = prediction.net.clearanceM * 100;
    const cls = cm < 0 ? "trajectory-miss" : cm < 2 ? "trajectory-warning" : "trajectory-safe";
    const text = `${cm >= 0 ? "+" : ""}${fmt(cm,1)} cm net clearance`;
    return `<span class="${cls}">${text}</span>`;
  }

  function trajectoryLandingOutcome(prediction) {
    const landing = prediction?.landing;
    const table = prediction?.table;
    if (!landing || !table) return null;
    if (!prediction.net?.crossed || landing.x < table.length / 2) return "Predicted before the net";
    if (landing.x > table.length) return "Predicted long";
    if (Math.abs(landing.y) > table.width / 2) return "Predicted off the side";
    if (landing.x < 0) return "Predicted behind the robot end";
    return prediction.onTable ? "Predicted on the table" : "Predicted outside the table";
  }

  function landingDescription(prediction) {
    const clearance = clearanceHtml(prediction);
    if (prediction.serve) {
      if (!prediction.landing) return `<strong class="trajectory-miss">Invalid modeled serve</strong> · no first bounce was found.`;
      const first = prediction.serve.firstBounceValid ? "robot-side first bounce" : "first bounce is not on the robot side";
      const net = prediction.serve.netValid ? `${fmt(prediction.net.clearanceM * 100,1)} cm net clearance` : prediction.net.hit ? "net contact" : "net not legally crossed after the first bounce";
      const second = prediction.serve.secondBounceValid
        ? `receiver-side first bounce at x ${fmt(prediction.secondBounce.x,2)} m, y ${fmt(prediction.secondBounce.y,2)} m`
        : prediction.secondBounce
          ? `second table contact is outside the receiver side at x ${fmt(prediction.secondBounce.x,2)} m, y ${fmt(prediction.secondBounce.y,2)} m`
          : "no receiver-side first bounce";
      const third = prediction.serve.receiverSecondBounceValid
        ? `Receiver-side second bounce at x ${fmt(prediction.thirdBounce.x,2)} m, y ${fmt(prediction.thirdBounce.y,2)} m.`
        : prediction.thirdBounce
          ? `Receiver-side second bounce would be outside the table at x ${fmt(prediction.thirdBounce.x,2)} m, y ${fmt(prediction.thirdBounce.y,2)} m.`
          : prediction.thirdArcClipped
            ? "Third arc continues to the 0.5 m display limit outside the table."
            : "No receiver-side second bounce is predicted.";
      const result = prediction.serve.valid ? "Valid modeled serve" : "Invalid modeled serve";
      const className = prediction.serve.valid ? "trajectory-safe" : "trajectory-miss";
      return `<strong class="${className}">${result}</strong> · ${first} at x ${fmt(prediction.landing.x,2)} m, y ${fmt(prediction.landing.y,2)} m.<br>${net} · ${second}.<br><span class="trajectory-third-bounce">${third}</span><br><small>Bounce placement is approximate; the published contact fit used specific balls and table hardware.</small>`;
    }
    if (prediction.status === "edge") return `<strong class="trajectory-miss">Predicted table-edge contact</strong>.`;
    if (prediction.status === "net") return `<strong class="trajectory-miss">Predicted net contact</strong> · ${clearance}.`;
    if (!prediction.landing) return `<strong class="trajectory-warning">No landing found</strong> · ${clearance}.`;
    const playableLanding = prediction.onTable && prediction.net.crossed && prediction.landing.x >= prediction.table.length / 2;
    const className = playableLanding ? "trajectory-safe" : "trajectory-miss";
    const result = trajectoryLandingOutcome(prediction);
    const second = prediction.secondBounce
      ? `<br><span class="trajectory-second-bounce">Second bounce estimate · x ${fmt(prediction.secondBounce.x,2)} m, y ${fmt(prediction.secondBounce.y,2)} m, ${fmt(prediction.secondBounce.t - prediction.landing.t,2)} s after the first.</span>`
      : prediction.postBounceClipped
        ? `<br><span class="trajectory-second-bounce">Post-bounce flight continues more than 0.5 m beyond the table.</span>`
        : "";
    const uncertainty = prediction.postBouncePoints?.length
      ? `<br><small>Post-bounce placement is approximate; the published contact fit used specific balls and table hardware.</small>`
      : "";
    return `<strong class="${className}">${result}</strong> · x ${fmt(prediction.landing.x,2)} m, y ${fmt(prediction.landing.y,2)} m, flight ${fmt(prediction.landing.t,2)} s.<br>${clearance}${second}${uncertainty}`;
  }

  function trajectoryPlanWarning(label, prediction) {
    if (!prediction) return `“${label}”: the trajectory model could not predict a landing. The shot will still be sent.`;
    if (prediction.serve && !prediction.serve.valid) {
      if (!prediction.serve.firstBounceValid) return `“${label}”: modeled first serve bounce is not on the robot side. The shot will still be sent.`;
      if (!prediction.serve.netValid) return `“${label}”: modeled serve does not legally clear the net after its first bounce. The shot will still be sent.`;
      return `“${label}”: modeled receiver-side first serve bounce is not on the table. The shot will still be sent.`;
    }
    if (prediction.status === "net") return `“${label}”: modeled to hit the net. The shot will still be sent.`;
    if (prediction.status === "edge") return `“${label}”: modeled to contact a table edge. The shot will still be sent.`;
    if (!prediction.landing) return `“${label}”: no modeled landing was found. The shot will still be sent.`;
    const outcome = trajectoryLandingOutcome(prediction);
    if (!prediction.net.crossed || prediction.landing.x < prediction.table.length / 2) return `“${label}”: modeled to land before crossing the net at x ${fmt(prediction.landing.x,2)} m. The shot will still be sent.`;
    if (!prediction.onTable) return `“${label}”: ${outcome.toLowerCase()} at x ${fmt(prediction.landing.x,2)} m, y ${fmt(prediction.landing.y,2)} m. The shot will still be sent.`;
    return null;
  }

  function trajectoryWarningAcknowledgementKey(drill, warnings) {
    return JSON.stringify([drill.id, warnings]);
  }

  function trajectoryWarningAcknowledgementText(warnings) {
    const first = warnings[0];
    const more = warnings.length > 1 ? ` There ${warnings.length === 2 ? "is" : "are"} ${warnings.length - 1} more trajectory warning${warnings.length === 2 ? "" : "s"}.` : "";
    return `${first}${more} This is a model warning, not an invalid Nova command. You can still play the drill.`;
  }

  function metricTransform(width, height, bounds, padding = 20) {
    const spanX = Math.max(.001, bounds.maxX - bounds.minX);
    const spanY = Math.max(.001, bounds.maxY - bounds.minY);
    const scale = Math.min((width - padding * 2) / spanX, (height - padding * 2) / spanY);
    const usedW = spanX * scale;
    const usedH = spanY * scale;
    const left = (width - usedW) / 2;
    const top = (height - usedH) / 2;
    return {
      scale, bounds,
      sx: x => left + (x - bounds.minX) * scale,
      sy: y => top + (bounds.maxY - y) * scale,
      wx: x => bounds.minX + (x - left) / scale,
      wy: y => bounds.maxY - (y - top) / scale,
    };
  }

  function topBounds(prediction, calibration, margin = .28) {
    const table = calibration.table;
    const allPoints = prediction.points.concat(prediction.postBouncePoints || [], prediction.thirdArcPoints || []);
    const xs = allPoints.map(p => p.x).concat([0, table.length, calibration.pose.x]);
    const ys = allPoints.map(p => p.y).concat([-table.width/2, table.width/2, calibration.pose.y]);
    return { minX: Math.min(...xs) - margin, maxX: Math.max(...xs) + margin, minY: Math.min(...ys) - margin, maxY: Math.max(...ys) + margin };
  }

  const SECOND_BOUNCE_COLOR = "#ff79c6";
  const THIRD_BOUNCE_COLOR = "#ffd166";
  const trajectoryColor = prediction => prediction.status === "table" ? "#55c98c" : prediction.status === "net" ? "#e76a73" : "#e4b85c";
  function trajectoryLegendHtml(prediction) {
    if (!prediction?.postBouncePoints?.length) return "";
    const firstLabel = prediction.serve ? "Server bounce" : "First bounce";
    const secondLabel = prediction.serve ? "Receiver first bounce" : "Second bounce";
    const third = prediction.thirdArcPoints?.length
      ? `<span><i style="--bounce-color:${THIRD_BOUNCE_COLOR}">3</i>Receiver second bounce</span>`
      : "";
    return `<div class="trajectory-bounce-legend" aria-label="Trajectory colors"><span><i style="--bounce-color:${trajectoryColor(prediction)}">1</i>${firstLabel}</span><span><i style="--bounce-color:${SECOND_BOUNCE_COLOR}">2</i>${secondLabel}</span>${third}</div>`;
  }
  const trajectoryPath = (points, tr, verticalAxis = "y") => points.map((point, index) =>
    `${index ? "L" : "M"} ${fmt(tr.sx(point.x),2)} ${fmt(tr.sy(point[verticalAxis]),2)}`
  ).join(" ");

  function topTrajectorySvg(prediction, width = 600, height = 310) {
    const c = library.calibration;
    const table = c.table;
    const tr = metricTransform(width, height, topBounds(prediction, c, .24), 18);
    const color = trajectoryColor(prediction);
    const path = trajectoryPath(prediction.points, tr);
    const secondArc = trajectoryPath(prediction.postBouncePoints || [], tr);
    const thirdArc = trajectoryPath(prediction.thirdArcPoints || [], tr);
    const rx = tr.sx(c.pose.x), ry = tr.sy(c.pose.y);
    return `<svg class="shot-top-view" viewBox="0 0 ${width} ${height}" role="img" aria-label="Predicted top view with all rendered bounce positions">
      <rect x="${tr.sx(0)}" y="${tr.sy(table.width/2)}" width="${tr.sx(table.length)-tr.sx(0)}" height="${tr.sy(-table.width/2)-tr.sy(table.width/2)}" rx="4" fill="#183e58" stroke="#7fa2bb" stroke-width="2"/>
      <line x1="${tr.sx(table.length/2)}" y1="${tr.sy(table.width/2)}" x2="${tr.sx(table.length/2)}" y2="${tr.sy(-table.width/2)}" stroke="#d4dbe5" stroke-width="3"/>
      <path d="${path}" fill="none" stroke="${color}" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
      ${secondArc ? `<path d="${secondArc}" fill="none" stroke="${SECOND_BOUNCE_COLOR}" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>` : ""}
      ${thirdArc ? `<path d="${thirdArc}" fill="none" stroke="${THIRD_BOUNCE_COLOR}" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>` : ""}
      <circle cx="${rx}" cy="${ry}" r="7" fill="#32bda2" stroke="#d5fff6" stroke-width="2"/>
      ${prediction.landing ? `<circle cx="${tr.sx(prediction.landing.x)}" cy="${tr.sy(prediction.landing.y)}" r="7" fill="${color}" stroke="#fff" stroke-width="2"/>` : ""}
      ${prediction.secondBounce ? `<circle cx="${tr.sx(prediction.secondBounce.x)}" cy="${tr.sy(prediction.secondBounce.y)}" r="7" fill="${SECOND_BOUNCE_COLOR}" stroke="#fff" stroke-width="2"/>` : ""}
      ${prediction.thirdBounce ? `<circle cx="${tr.sx(prediction.thirdBounce.x)}" cy="${tr.sy(prediction.thirdBounce.y)}" r="7" fill="${THIRD_BOUNCE_COLOR}" stroke="#fff" stroke-width="2"/>` : ""}
    </svg>`;
  }

  function miniPreviewBounds(calibration, prediction = null) {
    const table = calibration.table;
    const xPad = Math.max(.06, table.length * .025);
    const yPad = Math.max(.05, table.width * .035);
    const postPoints = (prediction?.postBouncePoints || []).concat(prediction?.thirdArcPoints || []);
    const xs = postPoints.map(point => point.x).concat([0, table.length, calibration.pose.x]);
    const ys = postPoints.map(point => point.y).concat([-table.width / 2, table.width / 2, calibration.pose.y]);
    return {
      minX: Math.min(...xs) - xPad,
      maxX: Math.max(...xs) + xPad,
      minY: Math.min(...ys) - yPad,
      maxY: Math.max(...ys) + yPad,
    };
  }

  function miniTopTrajectorySvg(prediction) {
    const c = library.calibration;
    const table = c.table;
    const width = 188, height = 98;
    const bounds = miniPreviewBounds(c, prediction);
    const tr = metricTransform(width, height, bounds, 3);
    const color = trajectoryColor(prediction);
    const clipId = `mini-top-${Math.random().toString(36).slice(2)}`;
    const path = trajectoryPath(prediction.points, tr);
    const secondArc = trajectoryPath(prediction.postBouncePoints || [], tr);
    const thirdArc = trajectoryPath(prediction.thirdArcPoints || [], tr);
    return `<svg class="mini-trajectory mini-top-trajectory" viewBox="0 0 ${width} ${height}" aria-label="Predicted top view with bounce positions">
      <defs><clipPath id="${clipId}"><rect x="1" y="1" width="${width-2}" height="${height-2}" rx="5"/></clipPath></defs>
      <g clip-path="url(#${clipId})">
        <rect x="${tr.sx(0)}" y="${tr.sy(table.width/2)}" width="${tr.sx(table.length)-tr.sx(0)}" height="${tr.sy(-table.width/2)-tr.sy(table.width/2)}" fill="#17384e" stroke="#7897ad" stroke-width="1"/>
        <line x1="${tr.sx(table.length/2)}" y1="${tr.sy(table.width/2)}" x2="${tr.sx(table.length/2)}" y2="${tr.sy(-table.width/2)}" stroke="#c9d2dc" stroke-width="1.5"/>
        <path d="${path}" fill="none" stroke="${color}" stroke-width="2.25" stroke-linecap="round"/>
        ${secondArc ? `<path d="${secondArc}" fill="none" stroke="${SECOND_BOUNCE_COLOR}" stroke-width="3.5" stroke-linecap="round"/>` : ""}
        ${thirdArc ? `<path d="${thirdArc}" fill="none" stroke="${THIRD_BOUNCE_COLOR}" stroke-width="3.5" stroke-linecap="round"/>` : ""}
        <circle cx="${tr.sx(c.pose.x)}" cy="${tr.sy(c.pose.y)}" r="3.5" fill="#32bda2"/>
        ${prediction.landing ? `<circle cx="${tr.sx(prediction.landing.x)}" cy="${tr.sy(prediction.landing.y)}" r="4" fill="${color}" stroke="#fff" stroke-width="1"/>` : ""}
        ${prediction.secondBounce ? `<circle cx="${tr.sx(prediction.secondBounce.x)}" cy="${tr.sy(prediction.secondBounce.y)}" r="4" fill="${SECOND_BOUNCE_COLOR}" stroke="#fff" stroke-width="1"/>` : ""}
        ${prediction.thirdBounce ? `<circle cx="${tr.sx(prediction.thirdBounce.x)}" cy="${tr.sy(prediction.thirdBounce.y)}" r="4" fill="${THIRD_BOUNCE_COLOR}" stroke="#fff" stroke-width="1"/>` : ""}
      </g>
    </svg>`;
  }

  function miniSideTrajectorySvg(prediction) {
    const c = library.calibration;
    const table = c.table;
    const width = 188, height = 48;
    const xPad = Math.max(.06, table.length * .025);
    const minX = Math.min(-xPad, c.pose.x - xPad);
    const maxX = Math.max(table.length + xPad, c.pose.x + xPad);
    const visibleMaxZ = Math.max(
      (prediction.points[0]?.z ?? .24) + .05,
      table.netHeight + .06,
      Math.min(.85, Math.max(...prediction.points.concat(prediction.postBouncePoints || [], prediction.thirdArcPoints || []).map(point => point.z)) + .035)
    );
    const bounds = { minX, maxX, minY: -.015, maxY: visibleMaxZ };
    const tr = metricTransform(width, height, bounds, 2);
    const color = trajectoryColor(prediction);
    const clipId = `mini-side-${Math.random().toString(36).slice(2)}`;
    const path = trajectoryPath(prediction.points, tr, "z");
    const secondArc = trajectoryPath(prediction.postBouncePoints || [], tr, "z");
    const thirdArc = trajectoryPath(prediction.thirdArcPoints || [], tr, "z");
    return `<svg class="mini-trajectory mini-side-trajectory" viewBox="0 0 ${width} ${height}" aria-label="Predicted side view with bounce positions">
      <defs><clipPath id="${clipId}"><rect x="1" y="1" width="${width-2}" height="${height-2}" rx="5"/></clipPath></defs>
      <g clip-path="url(#${clipId})">
        <line x1="${tr.sx(0)}" y1="${tr.sy(0)}" x2="${tr.sx(table.length)}" y2="${tr.sy(0)}" stroke="#7890aa" stroke-width="2"/>
        <line x1="${tr.sx(table.length/2)}" y1="${tr.sy(0)}" x2="${tr.sx(table.length/2)}" y2="${tr.sy(table.netHeight)}" stroke="#d2d9e2" stroke-width="1.5"/>
        <path d="${path}" fill="none" stroke="${color}" stroke-width="2.25" stroke-linecap="round"/>
        ${secondArc ? `<path d="${secondArc}" fill="none" stroke="${SECOND_BOUNCE_COLOR}" stroke-width="3.5" stroke-linecap="round"/>` : ""}
        ${thirdArc ? `<path d="${thirdArc}" fill="none" stroke="${THIRD_BOUNCE_COLOR}" stroke-width="3.5" stroke-linecap="round"/>` : ""}
        ${prediction.landing ? `<circle cx="${tr.sx(prediction.landing.x)}" cy="${tr.sy(prediction.ballRadius)}" r="3.5" fill="${color}" stroke="#fff" stroke-width="1"/>` : ""}
        ${prediction.secondBounce ? `<circle cx="${tr.sx(prediction.secondBounce.x)}" cy="${tr.sy(prediction.ballRadius)}" r="3.5" fill="${SECOND_BOUNCE_COLOR}" stroke="#fff" stroke-width="1"/>` : ""}
        ${prediction.thirdBounce ? `<circle cx="${tr.sx(prediction.thirdBounce.x)}" cy="${tr.sy(prediction.ballRadius)}" r="3.5" fill="${THIRD_BOUNCE_COLOR}" stroke="#fff" stroke-width="1"/>` : ""}
      </g>
    </svg>`;
  }

  function sideTrajectorySvg(prediction, width = 760, height = 330) {
    const c = library.calibration;
    const table = c.table;
    const allPoints = prediction.points.concat(prediction.postBouncePoints || [], prediction.thirdArcPoints || []);
    const xs = allPoints.map(p => p.x).concat([c.pose.x, 0, table.length]);
    const maxZ = Math.max(prediction.points[0]?.z ?? .24, ...allPoints.map(p => p.z), table.netHeight) + .12;
    const bounds = { minX: Math.min(...xs) - .25, maxX: Math.max(...xs) + .25, minY: -.08, maxY: maxZ };
    const tr = metricTransform(width, height, bounds, 24);
    const color = trajectoryColor(prediction);
    const path = trajectoryPath(prediction.points, tr, "z");
    const secondArc = trajectoryPath(prediction.postBouncePoints || [], tr, "z");
    const thirdArc = trajectoryPath(prediction.thirdArcPoints || [], tr, "z");
    const surfaceY = tr.sy(0);
    const netHeightLabel = Math.abs(table.netHeight - regulationTable().netHeight) > 1e-6
      ? `<text x="${tr.sx(table.length/2)+8}" y="${tr.sy(table.netHeight)-6}" fill="#d7dee7" font-size="12">${fmt(table.netHeight*100,2)} cm net</text>`
      : "";
    return `<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Scale-accurate side trajectory with all rendered bounce positions">
      <line x1="${tr.sx(0)}" y1="${surfaceY}" x2="${tr.sx(table.length)}" y2="${surfaceY}" stroke="#7890aa" stroke-width="6"/>
      <line x1="${tr.sx(table.length/2)}" y1="${surfaceY}" x2="${tr.sx(table.length/2)}" y2="${tr.sy(table.netHeight)}" stroke="#d2d9e2" stroke-width="4"/>
      <path d="${path}" fill="none" stroke="${color}" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"/>
      ${secondArc ? `<path d="${secondArc}" fill="none" stroke="${SECOND_BOUNCE_COLOR}" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>` : ""}
      ${thirdArc ? `<path d="${thirdArc}" fill="none" stroke="${THIRD_BOUNCE_COLOR}" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"/>` : ""}
      ${prediction.landing ? `<circle cx="${tr.sx(prediction.landing.x)}" cy="${tr.sy(prediction.ballRadius)}" r="7" fill="${color}" stroke="#fff" stroke-width="2"/>` : ""}
      ${prediction.secondBounce ? `<circle cx="${tr.sx(prediction.secondBounce.x)}" cy="${tr.sy(prediction.ballRadius)}" r="7" fill="${SECOND_BOUNCE_COLOR}" stroke="#fff" stroke-width="2"/>` : ""}
      ${prediction.thirdBounce ? `<circle cx="${tr.sx(prediction.thirdBounce.x)}" cy="${tr.sy(prediction.ballRadius)}" r="7" fill="${THIRD_BOUNCE_COLOR}" stroke="#fff" stroke-width="2"/>` : ""}
      ${netHeightLabel}
    </svg>`;
  }

  function intervalSideTrajectorySvg(node, variation, width = 760, height = 260) {
    const { predictions, representative } = intervalPredictionSupport(node, variation);
    if (!representative) return `<div class="interval-side-empty" role="img" aria-label="No valid side-view trajectory">No valid side-view trajectory</div>`;

    const table = representative.table;
    const clipAtMaxX = (points, maxX) => {
      if (!points.length) return [];
      const clipped = [];
      for (const current of points) {
        if (current.x <= maxX) { clipped.push(current); continue; }
        const previous = clipped[clipped.length - 1];
        if (previous && current.x > previous.x) {
          const ratio = (maxX - previous.x) / (current.x - previous.x);
          clipped.push(Object.fromEntries(Object.keys(current).map(key => [key,
            typeof current[key] === "number" && typeof previous[key] === "number"
              ? previous[key] + (current[key] - previous[key]) * ratio : current[key]])));
        }
        break;
      }
      return clipped;
    };
    const segments = prediction => [
      prediction.points || [],
      node.type === "shot" ? clipAtMaxX(prediction.postBouncePoints || [], table.length + .2) : prediction.postBouncePoints || [],
      prediction.thirdArcPoints || [],
    ];
    const allPoints = predictions.flatMap(prediction => segments(prediction).flat());
    const representativePoints = segments(representative).flat();
    const xs = allPoints.concat(representativePoints).map(point => point.x).concat([0, table.length]);
    const zs = allPoints.concat(representativePoints).map(point => point.z).concat([table.netHeight]);
    const measuredBounds = {
      minX: Math.min(...xs) - .03,
      maxX: Math.max(...xs) + .03,
      maxY: Math.max(...zs) + .02,
    };
    const previousBounds = trajectoryPlotBoundsByNodeId.get(node.id);
    const bounds = previousBounds ? {
      minX: Math.min(previousBounds.minX, measuredBounds.minX),
      maxX: Math.max(previousBounds.maxX, measuredBounds.maxX),
      maxY: Math.max(previousBounds.maxY, measuredBounds.maxY),
    } : measuredBounds;
    trajectoryPlotBoundsByNodeId.set(node.id, bounds);
    // This compact editor plot deliberately gives height its own scale. Keeping
    // a single physical x/z scale left most of a phone-width SVG empty and made
    // the arc-height differences unreadable.
    const horizontalPadding = 8, topPadding = 7, surfaceY = height - 32;
    const tr = {
      sx: value => horizontalPadding + (value - bounds.minX) / Math.max(.001, bounds.maxX - bounds.minX) * (width - horizontalPadding * 2),
      sy: value => surfaceY - value / Math.max(.001, bounds.maxY) * (surfaceY - topPadding),
    };
    const clipId = `interval-side-${String(node.id).replace(/[^a-zA-Z0-9_-]/g, "")}`;
    const zAtX = (points, x) => {
      for (let index = 1; index < points.length; index += 1) {
        const a = points[index - 1], b = points[index];
        if ((a.x - x) * (b.x - x) > 0 || Math.abs(b.x - a.x) < 1e-9) continue;
        const ratio = (x - a.x) / (b.x - a.x);
        if (ratio >= 0 && ratio <= 1) return a.z + ratio * (b.z - a.z);
      }
      return null;
    };
    const bandForArc = arc => {
      const columns = Array.from({ length: 76 }, (_, index) => {
        const x = bounds.minX + index / 75 * (bounds.maxX - bounds.minX);
        const values = predictions.map(prediction => zAtX(segments(prediction)[arc], x)).filter(Number.isFinite);
        return values.length >= 2 ? { x, low90:distributionQuantile(values,.05), high90:distributionQuantile(values,.95), low50:distributionQuantile(values,.25), high50:distributionQuantile(values,.75) } : null;
      }).filter(Boolean);
      const path = (lowKey, highKey) => columns.length < 2 ? "" : [
        ...columns.map((column, index) => `${index ? "L" : "M"} ${fmt(tr.sx(column.x),2)} ${fmt(tr.sy(column[highKey]),2)}`),
        ...[...columns].reverse().map(column => `L ${fmt(tr.sx(column.x),2)} ${fmt(tr.sy(column[lowKey]),2)}`), "Z",
      ].join(" ");
      const outer = path("low90","high90"), inner = path("low50","high50");
      return `${outer ? `<path d="${outer}" class="interval-side-band outer arc-${arc+1}"/>` : ""}${inner ? `<path d="${inner}" class="interval-side-band inner arc-${arc+1}"/>` : ""}`;
    };
    const trajectoryBands = [0,1,2].map(bandForArc).join("");
    const faintPaths = predictions.map(prediction => segments(prediction).map((points, arc) => points.length > 1
      ? `<path d="${trajectoryPath(points, tr, "z")}" class="interval-side-sample arc-${arc+1}"/>` : "").join("")).join("");
    const representativePaths = segments(representative).map((points, arc) => points.length > 1
      ? `<path d="${trajectoryPath(points, tr, "z")}" class="interval-side-representative arc-${arc+1}"/>` : "").join("");

    const bounceDistribution = (key, arc, offset) => {
      const values = predictions.map(prediction => prediction[key]?.x).filter(Number.isFinite);
      if (!values.length) return "";
      const line = (lo, hi, kind) => `<line x1="${tr.sx(distributionQuantile(values,lo))}" y1="${surfaceY+offset}" x2="${tr.sx(distributionQuantile(values,hi))}" y2="${surfaceY+offset}" class="interval-bounce-band ${kind} arc-${arc}"/>`;
      return line(.05,.95,"outer") + (values.length > 1 ? line(.25,.75,"inner") : "");
    };
    const bounceBaseline = 21;
    const bounceBands = bounceDistribution("landing",1,bounceBaseline) + bounceDistribution("secondBounce",2,bounceBaseline) + bounceDistribution("thirdBounce",3,bounceBaseline);
    const netHeights = predictions.map(prediction => Number.isFinite(prediction.net?.z)
      ? prediction.net.z : Number.isFinite(prediction.net?.clearanceM)
        ? table.netHeight + representative.ballRadius + prediction.net.clearanceM : null).filter(Number.isFinite);
    const clearanceArc = node.type === "serve" ? 2 : 1;
    const clearanceBracket = netHeights.length ? `<g class="interval-clearance-bracket arc-${clearanceArc}">
      <line x1="${tr.sx(table.length/2)+9}" y1="${tr.sy(distributionQuantile(netHeights,.05))}" x2="${tr.sx(table.length/2)+9}" y2="${tr.sy(distributionQuantile(netHeights,.95))}"/>
      <line x1="${tr.sx(table.length/2)+4}" y1="${tr.sy(distributionQuantile(netHeights,.05))}" x2="${tr.sx(table.length/2)+14}" y2="${tr.sy(distributionQuantile(netHeights,.05))}"/>
      <line x1="${tr.sx(table.length/2)+4}" y1="${tr.sy(distributionQuantile(netHeights,.95))}" x2="${tr.sx(table.length/2)+14}" y2="${tr.sy(distributionQuantile(netHeights,.95))}"/>
    </g>` : "";
    const exact = predictions.length === 1;
    const millimeterRange = values => {
      if (!values.length) return "—";
      const low = distributionQuantile(values,.05) * 1000, high = distributionQuantile(values,.95) * 1000;
      return exact || Math.abs(high - low) < 1 ? `${fmt((low+high)/2,0)} mm` : `${fmt(low,0)}–${fmt(high,0)} mm`;
    };
    const netClearances = predictions.map(prediction => prediction.net?.clearanceM).filter(Number.isFinite);
    const postBounceArc = node.type === "serve" ? 3 : 2;
    const postBounceHeights = predictions.map(prediction => {
      const points = node.type === "serve" ? prediction.thirdArcPoints || [] : prediction.postBouncePoints || [];
      return points.length ? Math.max(...points.map(point => point.z)) : NaN;
    }).filter(Number.isFinite);
    const receiverSecondDistances = predictions.map(prediction => {
      const bounce = node.type === "serve" ? prediction.thirdBounce : prediction.secondBounce;
      if (bounce) return (table.length - bounce.x) * 1000;
      const clipped = node.type === "serve" ? prediction.thirdArcClipped : prediction.postBounceClipped;
      return clipped ? -500 : NaN;
    }).filter(Number.isFinite);
    const secondBounceValue = (() => {
      if (!receiverSecondDistances.length) return "—";
      const low = distributionQuantile(receiverSecondDistances,.05), high = distributionQuantile(receiverSecondDistances,.95);
      const category = low >= 100 ? "Short" : high <= -100 ? "Long" : "Half-short";
      const clippedBeyondHorizon = receiverSecondDistances.some(distance => distance <= -500);
      const distance = low >= 0
        ? `${fmt(low,0)}–${fmt(high,0)} mm before end`
        : high <= 0
          ? clippedBeyondHorizon
            ? Math.abs(high) >= 499 ? "at least 500 mm past end" : `${fmt(Math.abs(high),0)}–500+ mm past end`
            : `${fmt(Math.abs(high),0)}–${fmt(Math.abs(low),0)} mm past end`
          : `${fmt(Math.abs(low),0)} mm past to ${fmt(high,0)} mm before end`;
      return `${category} · ${distance}`;
    })();
    const metricSummary = `<dl class="interval-metric-summary">
      <div><dt>Net clearance</dt><dd class="interval-metric-value arc-${clearanceArc}">${millimeterRange(netClearances)}</dd></div>
      <div><dt>Post bounce height</dt><dd class="interval-metric-value arc-${postBounceArc}">${millimeterRange(postBounceHeights)}</dd></div>
      <div><dt>Second bounce</dt><dd class="interval-metric-value arc-${postBounceArc}">${secondBounceValue}</dd></div>
    </dl>`;
    const legend = exact
      ? `<span><i class="arc-1"></i>Exact trajectory</span>`
      : `<span><i class="arc-1"></i>1</span><span><i class="arc-2"></i>2</span>${node.type === "serve" ? `<span><i class="arc-3"></i>3</span>` : ""}<span class="distribution-key">bands 50/90%</span>`;

    return `<figure class="interval-side-figure trajectory-view-shell" data-camera-shell="side" style="--arc-1:${ARC_COLORS[0]};--arc-2:${ARC_COLORS[1]};--arc-3:${ARC_COLORS[2]}">
      <button type="button" class="view-lock-button" data-camera-lock="side" aria-label="Unlock side-view camera" aria-pressed="true">🔒</button>
      <svg class="interval-side-view" data-camera-view="side" viewBox="0 0 ${width} ${height}" role="img" aria-label="Side-view trajectories for this ${node.type === "serve" ? "serve through both table bounces" : "shot"}">
        <defs><clipPath id="${clipId}"><rect x="1" y="1" width="${width-2}" height="${height-2}" rx="10"/></clipPath></defs>
        <g clip-path="url(#${clipId})" data-camera-content>
          <line x1="${tr.sx(0)}" y1="${tr.sy(0)}" x2="${tr.sx(table.length)}" y2="${tr.sy(0)}" class="interval-side-table"/>
          <line x1="${tr.sx(table.length/2)}" y1="${tr.sy(0)}" x2="${tr.sx(table.length/2)}" y2="${tr.sy(table.netHeight)}" class="interval-side-net"/>
          ${trajectoryBands}
          ${faintPaths}
          ${representativePaths}
          ${bounceBands}
          ${clearanceBracket}
          ${[representative.landing,representative.secondBounce,representative.thirdBounce].map((bounce,index) => bounce ? `<circle cx="${tr.sx(bounce.x)}" cy="${tr.sy(representative.ballRadius)}" r="5" class="interval-bounce-point arc-${index+1}"/>` : "").join("")}
        </g>
      </svg>
      <figcaption><span class="interval-side-legend">${legend}</span>${metricSummary}</figcaption>
    </figure>`;
  }

  function radians(deg) { return deg * Math.PI / 180; }
  function degrees(rad) { return rad * 180 / Math.PI; }

  function setCalibrationTab(tab) {
    const active = ["guided", "pose", "table"].includes(tab) ? tab : "guided";
    els.calibrationGuidedPanel.hidden = active !== "guided";
    els.calibrationPosePanel.hidden = active !== "pose";
    els.calibrationTablePanel.hidden = active !== "table";
    els.calibrationGuidedTab.classList.toggle("active", active === "guided");
    els.calibrationPoseTab.classList.toggle("active", active === "pose");
    els.calibrationTableTab.classList.toggle("active", active === "table");
  }

  function currentPoseSession() {
    const session = PoseCalibration.sanitizeSession(library.calibration.poseSession || {}, library.calibration.pose);
    session.pose = { ...currentRobotPose() };
    library.calibration.poseSession = session;
    return session;
  }

  const MANUAL_POSE_PRIOR = Object.freeze({ xCm: 5, yCm: 5, yawDeg: 3, pitchDeg: 3, rollDeg: 3, landingCm: 5, measurementCm: 2 });
  const MAX_POSE_CALIBRATION_SHOTS = 7;
  function poseSharedGeometry(pose = currentRobotPose()) {
    const table = library.calibration.table;
    const minX = Math.min(-.45, pose.x - .55);
    const maxX = Math.max(table.length + .15, pose.x + .55);
    const minY = Math.min(-table.width/2 - .18, pose.y - .35);
    const maxY = Math.max(table.width/2 + .18, pose.y + .35);
    const minZ = Math.min(-library.calibration.tableHeight - .03, pose.z - .15);
    const maxZ = .68;
    const spanX = maxX-minX, spanY = maxY-minY, spanZ = maxZ-minZ;
    const scale = Math.min(600/spanX, 334/spanY, 640/spanX, 228/spanZ);
    const topWidth = spanX*scale, topHeight = spanY*scale;
    const sideWidth = spanX*scale, sideHeight = spanZ*scale;
    const sharedRight = 684;
    const sharedLeft = sharedRight-topWidth;
    return {
      minX, maxX, minY, maxY, minZ, maxZ, scale,
      top: { left:sharedLeft, top:(420-topHeight)/2, width:topWidth, height:topHeight },
      side: { left:sharedLeft, right:sharedRight, top:16+(228-sideHeight)/2, bottom:16+(228+sideHeight)/2 },
    };
  }

  function predictedIncidenceDeg(prediction) {
    const points = prediction?.points || [];
    if (points.length < 2) return 30;
    const end = points[points.length - 1];
    let previous = points[points.length - 2];
    for (let index = points.length - 2; index >= 0; index -= 1) {
      if (Math.abs(points[index].z - end.z) >= .01) { previous = points[index]; break; }
    }
    const horizontal = Math.hypot(end.x - previous.x, end.y - previous.y);
    return clamp(degrees(Math.atan2(Math.abs(end.z - previous.z), Math.max(.001, horizontal))), 8, 85, 30);
  }

  function verificationShotForTarget(target, pose = currentRobotPose()) {
    const calibration = calibrationAtPose(pose);
    const aimDeg = degrees(Math.atan2(target.y - pose.y, target.x - pose.x)) - pose.yawDeg;
    const deep = target.x > library.calibration.table.length * .72;
    const seeds = deep
      ? [[7.2,16,10],[6.5,4,14],[8,-4,8]]
      : [[5.4,4,13],[4.8,-10,17],[6,12,10]];
    const range = LaunchModel.hardwareSpeedRange(library.calibration.nova.speedModel);
    const candidates = seeds.map(([speedMps, spinRps, elevationDeg]) => {
      const seed = { speedMps, spinRps, elevationDeg, aimDeg };
      const solution = DrillAdjustments.solveShotGoals(seed, {
        targetLanding: { x: target.x, y: target.y }, targetClearanceM: target.clearanceCm / 100,
        desiredSpeedMps: speedMps, desiredSpinRps: spinRps,
      }, candidate => predictTrajectory(candidate, calibration), {
        ...tuningElevationBounds(), minSpeedMps: range.minMps, maxSpeedMps: range.maxMps,
        landingScaleM: .012, clearanceScaleM: .006, speedScaleMps: .8, spinScaleRps: 10,
        maxIterations: 8, maxEvaluations: 24,
      });
      if (!solution?.prediction?.landing || solution.prediction.net?.hit) return null;
      const landingMiss = Math.hypot(solution.prediction.landing.x - target.x, solution.prediction.landing.y - target.y);
      const clearanceMiss = Math.abs(solution.prediction.net.clearanceM - target.clearanceCm / 100);
      return { ...solution, verificationScore: landingMiss / .08 + clearanceMiss / .03, landingMiss, clearanceMiss };
    }).filter(Boolean).sort((a,b) => a.verificationScore - b.verificationScore);
    const best = candidates[0];
    if (!best || best.landingMiss > .12 || best.clearanceMiss > .05) return null;
    const release = best.prediction.points?.[0] || pose;
    const flightDistanceM = Math.hypot(best.prediction.landing.x - finite(release.x, pose.x), best.prediction.landing.y - finite(release.y, pose.y));
    const incidenceDeg = predictedIncidenceDeg(best.prediction);
    const shotSigmaCm = Math.max(MANUAL_POSE_PRIOR.landingCm, GuidedCalibration.measurementSigmaM(flightDistanceM, incidenceDeg, { distanceNoisePerM: .015 }) * 100);
    return { ...best, incidenceDeg, shotSigmaCm };
  }

  function poseTablePoint(pose) {
    const bounds = poseSharedGeometry(poseCalibrationState?.pose || pose);
    const view = bounds.top;
    return {
      x: view.left + (pose.x - bounds.minX) * bounds.scale,
      y: view.top + (bounds.maxY - pose.y) * bounds.scale,
    };
  }

  function poseFromTablePoint(point, sourcePose = poseCalibrationState?.pose || {}) {
    const bounds = poseSharedGeometry(sourcePose);
    const view = bounds.top;
    return PoseCalibration.sanitizePose({
      ...sourcePose,
      x: bounds.minX + (point.x - view.left) / bounds.scale,
      y: bounds.maxY - (point.y - view.top) / bounds.scale,
    });
  }

  function initializePoseCalibration() {
    const session = currentPoseSession();
    const uncertainty = PoseCalibration.sanitizeUncertainty(session.uncertainty || MANUAL_POSE_PRIOR);
    const pose = { ...currentRobotPose() };
    const covariance = PoseCalibration.sanitizeCovariance(session.covariance, uncertainty);
    const plan = PoseCalibration.planCalibrationSequence(library.calibration.table, pose, uncertainty, { covariance, maxShots: 4 });
    poseCalibrationState = {
      pose,
      uncertainty,
      covariance,
      targets: plan.sequence,
      planStatus: plan.status,
      currentTarget: null,
      mode: "position",
      observations: [],
      landingMarks: [],
      recentTargets: [],
      shotsFired: 0,
      acceptedCount: 0,
      currentWatchGroup: null,
      verificationAttempted: false,
      verificationPassed: false,
      confidenceLimited: false,
      manuallyMoved: false,
      measurementViewport: null,
      tiltPriorSigma: { pitchDeg: uncertainty.pitchDeg, rollDeg: uncertainty.rollDeg },
      heightRangeMode: "ground",
    };
  }

  function posePriorUncertainty(state = poseCalibrationState) {
    return PoseCalibration.sanitizeUncertainty({ ...MANUAL_POSE_PRIOR, ...(state?.tiltPriorSigma || {}) });
  }

  function renderPoseCalibrationTable() {
    const state = poseCalibrationState;
    if (!state) return;
    const table = library.calibration.table;
    const shared = poseSharedGeometry(state.pose);
    const view = shared.top;
    const nearLeft = poseTablePoint({ x: 0, y: table.width / 2 });
    const farRight = poseTablePoint({ x: table.length, y: -table.width / 2 });
    const centreNear = poseTablePoint({ x: 0, y: 0 });
    const centreFar = poseTablePoint({ x: table.length, y: 0 });
    const netLeft = poseTablePoint({ x: table.length/2, y: table.width/2 + .15 });
    const netRight = poseTablePoint({ x: table.length/2, y: -table.width/2 - .15 });
    const robot = poseTablePoint(state.pose);
    const topBounds = shared;
    const robotTopScaleX = shared.scale;
    const robotTopScaleY = shared.scale;
    const novaLengthM = RobotGeometry.constants.NOVA_LENGTH_M;
    const novaWidthM = RobotGeometry.constants.NOVA_WIDTH_M;
    const novaRearOverhangM = .073;
    const novaFrontM = novaLengthM - novaRearOverhangM;
    const novaHalfWidthM = novaWidthM / 2;
    const yaw = radians(state.pose.yawDeg);
    const handle = { x: robot.x + Math.cos(yaw) * 76, y: robot.y - Math.sin(yaw) * 76 };
    const sigmaX = state.uncertainty.xCm / 100 * shared.scale;
    const sigmaY = state.uncertainty.yCm / 100 * shared.scale;
    const currentTarget = state.currentTarget;
    const gridCm = currentTarget?.gridCm || PoseCalibration.gridResolutionCm(state.uncertainty);
    const planGrid = state.mode === "position" ? "" : `<g class="pose-plan-grid">${[
      ...Array.from({ length: Math.floor(table.length * 100 / gridCm) + 1 }, (_, index) => {
        const x = poseTablePoint({ x: index * gridCm / 100, y: 0 }).x;
        return `<line x1="${x}" x2="${x}" y1="${view.top}" y2="${view.top + view.height}"/>`;
      }),
      ...Array.from({ length: Math.floor(table.width * 100 / gridCm) + 1 }, (_, index) => {
        const y = poseTablePoint({ x: 0, y: table.width / 2 - index * gridCm / 100 }).y;
        return `<line x1="${view.left}" x2="${view.left + view.width}" y1="${y}" y2="${y}"/>`;
      }),
    ].join("")}</g>`;
    const visibleTargets = state.mode === "position" ? [] : state.targets.slice(0, 1);
    const targets = visibleTargets.map((target, index) => {
      const point = poseTablePoint(target);
      const active = target.id === currentTarget?.id && state.mode !== "position";
      const observed = state.observations.some(item => item.targetId === target.id);
      return `<g class="pose-target ${active ? "active" : ""} ${observed ? "observed" : ""}">
        <circle cx="${point.x}" cy="${point.y}" r="${active ? 14 : 11}"/>${active ? "" : `<text x="${point.x}" y="${point.y + 4}">${index + 1}</text>`}
      </g>`;
    }).join("");
    const landings = state.landingMarks.map(mark => {
      const point = poseTablePoint(mark);
      return `<g class="pose-actual-landing"><path d="M ${point.x-7} ${point.y-7} L ${point.x+7} ${point.y+7} M ${point.x+7} ${point.y-7} L ${point.x-7} ${point.y+7}"/></g>`;
    }).join("");
    els.poseCalibrationTableSvg.innerHTML = `
      <rect class="pose-placement-ground" x="${view.left}" y="${view.top}" width="${view.width}" height="${view.height}" rx="8" data-pose-table-hit="1"/>
      <text class="pose-view-label" x="16" y="25">TOP VIEW</text>
      <rect class="pose-table-surface" x="${nearLeft.x}" y="${nearLeft.y}" width="${farRight.x-nearLeft.x}" height="${farRight.y-nearLeft.y}" rx="8" data-pose-table-hit="1"/>
      ${planGrid}
      <line class="pose-table-centre" x1="${centreNear.x}" x2="${centreFar.x}" y1="${centreNear.y}" y2="${centreFar.y}"/>
      <line class="pose-table-net" x1="${netLeft.x}" x2="${netRight.x}" y1="${netLeft.y}" y2="${netRight.y}"/>
      ${targets}${landings}
      <ellipse class="pose-uncertainty" cx="${robot.x}" cy="${robot.y}" rx="${Math.max(5,sigmaX)}" ry="${Math.max(5,sigmaY)}" transform="rotate(${-state.pose.yawDeg} ${robot.x} ${robot.y})"/>
      <line class="pose-direction-line" x1="${robot.x}" y1="${robot.y}" x2="${handle.x}" y2="${handle.y}"/>
      <g class="pose-robot" transform="translate(${robot.x} ${robot.y})" data-pose-drag="position">
        <rect class="pose-robot-hit" x="-24" y="-52" width="48" height="62" rx="12"/>
        <g transform="scale(${robotTopScaleX} ${robotTopScaleY}) rotate(${90-state.pose.yawDeg})">
          <path class="pose-robot-base" d="M -.068 0 Q -.078 -.004 -.078 -.012 L -.07 -.27 Q -.068 -.29 -.052 -.30 L .052 -.30 Q .068 -.29 .07 -.27 L .078 -.012 Q .078 -.004 .068 0 Z"/>
          <path class="pose-robot-hopper" d="M ${-novaHalfWidthM} .065 L -.084 -.145 Q -.08 -.16 -.064 -.165 L .064 -.165 Q .08 -.16 .084 -.145 L ${novaHalfWidthM} .065 L .06 ${novaRearOverhangM} L -.06 ${novaRearOverhangM} Z"/>
          <ellipse class="pose-robot-ring" cx="0" cy="-.242" rx=".036" ry=".018"/>
          <path class="pose-robot-body" d="M -.055 -.225 Q -.05 -.30 -.025 -.34 Q 0 -.375 .025 -.34 Q .05 -.30 .055 -.225 Z"/>
          <path class="pose-robot-head" d="M -.07 -.34 Q -.07 -.375 -.052 ${-novaFrontM} L .052 ${-novaFrontM} Q .07 -.375 .07 -.34 L .062 -.305 Q .055 -.29 .04 -.29 L -.04 -.29 Q -.055 -.29 -.062 -.305 Z"/>
          <path class="pose-robot-seam" d="M -.07 -.14 L .07 -.14 M -.045 -.32 Q 0 -.34 .045 -.32"/>
        </g>
      </g>
      <g class="pose-rotation-handle" data-pose-drag="rotation"><circle cx="${handle.x}" cy="${handle.y}" r="17"/><path d="M ${handle.x-7} ${handle.y} A 8 8 0 1 1 ${handle.x+6} ${handle.y-5}"/></g>
      `;
  }

  function robotSideProfileMarkup() {
    const novaRearOverhangM = .073;
    const novaFrontM = RobotGeometry.constants.NOVA_LENGTH_M - novaRearOverhangM;
    const novaTopM = -RobotGeometry.constants.NOVA_HEIGHT_M;
    return `<g class="robot-profile robot-profile-coarse">
      <path class="robot-profile-base" d="M .025 0 Q .008 -.004 .008 -.03 L 0 -.09 Q 0 -.108 .025 -.11 L .31 -.11 Q .33 -.108 .328 -.086 L .31 -.026 Q .308 0 .282 0 Z"/>
      <path class="robot-profile-base-panel robot-detail-medium" d="M .055 -.072 L .285 -.072 L .278 -.022 Q .277 -.012 .258 -.012 L .082 -.012 Q .064 -.012 .062 -.026 Z"/>
      <path class="robot-profile-hopper" d="M ${-novaRearOverhangM} ${novaTopM} L .115 -.321 Q .145 -.319 .148 -.294 L .158 -.108 L .012 -.108 Q -.015 -.11 -.032 -.133 L ${-novaRearOverhangM} -.18 Z"/>
      <path class="robot-profile-hopper-lip robot-detail-medium" d="M ${-novaRearOverhangM} ${novaTopM} L .115 -.321 Q .145 -.319 .148 -.294 L .146 -.278 L -.071 -.284 Z"/>
      <path class="robot-profile-hopper-panel robot-detail-medium" d="M -.055 -.255 L .125 -.252 L .135 -.14 L .01 -.14 Q -.014 -.142 -.029 -.159 L -.055 -.19 Z"/>
      <path class="robot-profile-hopper-ribs robot-detail-full" d="M -.045 -.28 L -.043 -.195 M -.025 -.28 L -.023 -.16 M -.005 -.28 L -.003 -.145 M .112 -.276 L .12 -.14 M .132 -.272 L .138 -.132"/>
      <ellipse class="robot-profile-ring" cx=".242" cy="-.112" rx=".04" ry=".014"/>
      <path class="robot-profile-body" d="M .14 -.12 Q .145 -.205 .195 -.268 Q .225 -.303 .265 -.29 Q .305 -.28 .328 -.225 L .328 -.16 Q .315 -.125 .276 -.112 L .205 -.105 Z"/>
      <path class="robot-profile-neck" d="M .302 -.258 Q .33 -.282 .35 -.252 L .354 -.165 Q .338 -.145 .318 -.158 Z"/>
      <path class="robot-profile-head" d="M .326 -.305 Q .337 -.325 .36 -.325 L .378 -.318 Q .391 -.31 ${novaFrontM} -.284 L .389 -.16 Q .386 -.13 .368 -.12 L .348 -.12 Q .327 -.127 .318 -.155 Q .306 -.19 .314 -.22 Q .307 -.265 .326 -.305 Z"/>
      <circle class="robot-profile-badge" cx=".242" cy="-.25" r=".034"/>
      <circle class="robot-profile-badge-dot" cx=".242" cy="-.25" r=".012"/>
      <path class="robot-profile-ribs robot-detail-medium" d="M .218 -.218 L .25 -.14 M .23 -.215 L .262 -.14 M .245 -.21 L .275 -.148"/>
      <path class="robot-profile-seam robot-detail-medium" d="M .03 -.052 L .305 -.052 M .15 -.155 Q .235 -.125 .314 -.16 M .344 -.22 Q .368 -.205 .389 -.215"/>
      <path class="robot-profile-cable robot-detail-full" d="M .334 -.148 Q .385 -.11 .368 -.042 Q .355 .012 .325 -.025 Q .305 -.052 .32 -.095"/>
      <path class="robot-profile-accent robot-detail-full" d="M .242 -.112 L .276 -.112"/>
    </g>`;
  }

  function renderPoseCalibrationSide() {
    const state = poseCalibrationState;
    if (!state) return;
    const table = library.calibration.table;
    const shared = poseSharedGeometry(state.pose);
    const { minX, maxX, minZ, maxZ, scale } = shared;
    const view = shared.side;
    const sx = x => view.left + (x - minX) * scale;
    const sy = z => view.bottom - (z - minZ) * scale;
    const robotX = sx(state.pose.x), robotY = sy(state.pose.z);
    const pitch = finite(state.pose.pitchDeg, 0);
    const handleLength = 88;
    const pitchRad = radians(pitch);
    const handle = { x: robotX + Math.cos(pitchRad) * handleLength, y: robotY - Math.sin(pitchRad) * handleLength };
    const tableLeft = sx(0), tableRight = sx(table.length), tableY = sy(0), floorY = sy(-library.calibration.tableHeight);
    const leftLegTop = sx(.46), rightLegTop = sx(table.length-.46), leftFoot = sx(.34), rightFoot = sx(table.length-.34);
    els.poseCalibrationSideSvg.innerHTML = `
      <rect class="pose-side-background" x="0" y="0" width="700" height="260"/>
      <text class="pose-view-label" x="16" y="22">SIDE VIEW</text>
      <line class="pose-floor-line" x1="0" x2="700" y1="${floorY}" y2="${floorY}"/>
      <g class="pose-table-profile">
        <rect class="pose-tabletop" x="${tableLeft}" y="${tableY}" width="${tableRight-tableLeft}" height="${Math.max(5,sy(-.045)-tableY)}" rx="2"/>
        <rect class="pose-table-apron" x="${tableLeft+5}" y="${sy(-.045)}" width="${tableRight-tableLeft-10}" height="${Math.max(5,sy(-.105)-sy(-.045))}" rx="2"/>
        <path class="pose-table-leg" d="M ${leftLegTop} ${sy(-.09)} L ${leftFoot} ${floorY-9} M ${rightLegTop} ${sy(-.09)} L ${rightFoot} ${floorY-9}"/>
        <path class="pose-table-brace" d="M ${leftLegTop} ${sy(-.13)} L ${sx(table.length/2-.28)} ${sy(-.54)} M ${rightLegTop} ${sy(-.13)} L ${sx(table.length/2+.28)} ${sy(-.54)} M ${leftFoot} ${sy(-.54)} H ${rightFoot}"/>
        <circle class="pose-table-caster" cx="${leftFoot}" cy="${floorY-5}" r="7"/><circle class="pose-table-caster" cx="${rightFoot}" cy="${floorY-5}" r="7"/>
      </g>
      <line class="pose-side-net" x1="${sx(table.length/2)}" x2="${sx(table.length/2)}" y1="${sy(0)}" y2="${sy(table.netHeight)}"/>
      <line class="pose-height-guide" x1="${robotX}" x2="${robotX}" y1="${robotY}" y2="${sy(-library.calibration.tableHeight)}"/>
      <g class="pose-side-robot" data-pose-side-drag="position" transform="translate(${robotX} ${robotY})"><rect class="pose-robot-hit" x="-24" y="-58" width="96" height="68" rx="12"/><g transform="scale(${scale}) rotate(${-pitch})">${robotSideProfileMarkup()}</g></g>
      <line class="pose-pitch-line" x1="${robotX}" y1="${robotY}" x2="${handle.x}" y2="${handle.y}"/>
      <g class="pose-pitch-handle" data-pose-side-drag="pitch"><circle cx="${handle.x}" cy="${handle.y}" r="17"/></g>`;
    state.sideTransform = { sx, sy, minX, maxX, minZ, maxZ, view };
  }

  function setPoseCalibrationView(view) {
    poseCalibrationView = view === "side" ? "side" : "top";
    const combined = poseCalibrationState?.mode === "position";
    els.poseCalibrationDialog.classList.toggle("pose-top-view", poseCalibrationView === "top");
    els.poseCalibrationDialog.classList.toggle("pose-combined-view", combined);
    els.poseCalibrationTableSvg.toggleAttribute("hidden", !combined && poseCalibrationView !== "top");
    els.poseCalibrationSideSvg.toggleAttribute("hidden", !combined && poseCalibrationView !== "side");
    els.poseTopViewBtn.setAttribute("aria-selected", String(poseCalibrationView === "top"));
    els.poseSideViewBtn.setAttribute("aria-selected", String(poseCalibrationView === "side"));
  }

  function poseMeasurementViewport(state, target, baseView, plotAspect) {
    if (!state.measurementViewport || state.measurementViewport.targetId !== target.id) {
      let longitudinalSpan = baseView.maxX - baseView.minX;
      let lateralSpan = baseView.maxY - baseView.minY;
      if (lateralSpan / longitudinalSpan > plotAspect) longitudinalSpan = lateralSpan / plotAspect;
      else lateralSpan = longitudinalSpan * plotAspect;
      state.measurementViewport = {
        targetId: target.id,
        centerX: (baseView.minX + baseView.maxX) / 2,
        centerY: (baseView.minY + baseView.maxY) / 2,
        baseLongitudinalSpan: longitudinalSpan,
        baseLateralSpan: lateralSpan,
        baseGridCm: baseView.gridCm,
        zoom: 1,
      };
    }
    const viewport = state.measurementViewport;
    const longitudinalSpan = viewport.baseLongitudinalSpan / viewport.zoom;
    const lateralSpan = viewport.baseLateralSpan / viewport.zoom;
    const desiredGridCm = viewport.baseGridCm / viewport.zoom;
    const gridCm = [1, 2, 5, 10, 20, 50].reduce((best, step) => Math.abs(step - desiredGridCm) < Math.abs(best - desiredGridCm) ? step : best);
    return {
      ...baseView,
      minX: viewport.centerX - longitudinalSpan / 2,
      maxX: viewport.centerX + longitudinalSpan / 2,
      minY: viewport.centerY - lateralSpan / 2,
      maxY: viewport.centerY + lateralSpan / 2,
      gridCm,
    };
  }

  function poseObservationMapSvg(target, baseView = null) {
    const table = library.calibration.table;
    const initialView = baseView || PoseCalibration.localMeasurementView(table, target, poseCalibrationState?.uncertainty, {
      pose: poseCalibrationState?.pose, covariance: poseCalibrationState?.covariance,
    });
    const viewWidth = 360;
    const viewHeight = window.matchMedia("(max-width: 760px)").matches ? 620 : 500;
    const maxPlotWidth = viewWidth, maxPlotHeight = viewHeight;
    const view = poseMeasurementViewport(poseCalibrationState, target, initialView, maxPlotWidth / maxPlotHeight);
    const longitudinalSpan = view.maxX - view.minX;
    const lateralSpan = view.maxY - view.minY;
    const pixelsPerMetre = Math.min(maxPlotWidth / lateralSpan, maxPlotHeight / longitudinalSpan);
    const plotWidth = lateralSpan * pixelsPerMetre;
    const plotHeight = longitudinalSpan * pixelsPerMetre;
    const plotLeft = (viewWidth - plotWidth) / 2;
    const plotTop = (viewHeight - plotHeight) / 2;
    const plotRight = plotLeft + plotWidth;
    const plotBottom = plotTop + plotHeight;
    const gridCm = view.gridCm;
    const stepM = gridCm / 100;
    const sx = y => plotLeft + (view.maxY - y) * pixelsPerMetre;
    const sy = x => plotTop + (view.maxX - x) * pixelsPerMetre;
    const inX = value => value >= view.minX - 1e-6 && value <= view.maxX + 1e-6;
    const inY = value => value >= view.minY - 1e-6 && value <= view.maxY + 1e-6;
    const expectedX = sx(target.y), expectedY = sy(target.x);
    const landingCovariance = PoseCalibration.expectedLandingCovariance(target, poseCalibrationState?.pose, poseCalibrationState?.covariance, poseCalibrationState?.uncertainty);
    const screenA = landingCovariance[1][1], screenB = landingCovariance[0][1], screenC = landingCovariance[0][0];
    const eigenSpread = Math.sqrt(Math.max(0, (screenA-screenC)**2 + 4*screenB**2));
    const eigenMajor = Math.max(1e-10, (screenA+screenC+eigenSpread)/2);
    const eigenMinor = Math.max(1e-10, (screenA+screenC-eigenSpread)/2);
    const confidence99 = Math.sqrt(9.210340371976184);
    const expectedEllipse = {
      rx: Math.sqrt(eigenMajor)*confidence99*pixelsPerMetre,
      ry: Math.sqrt(eigenMinor)*confidence99*pixelsPerMetre,
      angleDeg: Math.atan2(2*screenB,screenA-screenC)*90/Math.PI,
    };
    const tableMinX = Math.max(0, view.minX), tableMaxX = Math.min(table.length, view.maxX);
    const tableMinY = Math.max(-table.width/2, view.minY), tableMaxY = Math.min(table.width/2, view.maxY);
    const tableRect = tableMinX < tableMaxX && tableMinY < tableMaxY
      ? `<rect class="pose-feedback-table" x="${sx(tableMaxY)}" y="${sy(tableMaxX)}" width="${(tableMaxY-tableMinY)*pixelsPerMetre}" height="${(tableMaxX-tableMinX)*pixelsPerMetre}"/>` : "";
    const edgeWidth = Math.max(1.5, .02 * pixelsPerMetre);
    const centreWidth = Math.max(.65, .003 * pixelsPerMetre);
    const tableMarkings = `<g class="pose-table-markings" clip-path="url(#pose-feedback-plot-clip)">
      <line class="edge-line endline" x1="${sx(table.width/2)}" x2="${sx(-table.width/2)}" y1="${sy(.01)}" y2="${sy(.01)}" stroke-width="${edgeWidth}"/>
      <line class="edge-line endline" x1="${sx(table.width/2)}" x2="${sx(-table.width/2)}" y1="${sy(table.length-.01)}" y2="${sy(table.length-.01)}" stroke-width="${edgeWidth}"/>
      <line class="edge-line sideline" x1="${sx(table.width/2-.01)}" x2="${sx(table.width/2-.01)}" y1="${sy(0)}" y2="${sy(table.length)}" stroke-width="${edgeWidth}"/>
      <line class="edge-line sideline" x1="${sx(-table.width/2+.01)}" x2="${sx(-table.width/2+.01)}" y1="${sy(0)}" y2="${sy(table.length)}" stroke-width="${edgeWidth}"/>
      <line class="centre-line" x1="${sx(0)}" x2="${sx(0)}" y1="${sy(0)}" y2="${sy(table.length)}" stroke-width="${centreWidth}"/>
    </g>`;
    const netOverhangM = .1525;
    const netY = sy(table.length/2);
    const netLeft = sx(table.width/2 + netOverhangM);
    const netRight = sx(-table.width/2 - netOverhangM);
    const netMarkup = inX(table.length/2) ? `<g class="pose-net" clip-path="url(#pose-feedback-plot-clip)">
      <line class="pose-net-shadow" x1="${netLeft}" x2="${netRight}" y1="${netY}" y2="${netY}"/>
      <line class="pose-net-mesh" x1="${netLeft}" x2="${netRight}" y1="${netY}" y2="${netY}"/>
      <circle class="pose-net-post" cx="${netLeft}" cy="${netY}" r="4"/><circle class="pose-net-post" cx="${netRight}" cy="${netY}" r="4"/>
    </g>` : "";
    const horizontalLandmarks = [
      { value: 0, label: "NEAR ENDLINE", kind: "near-endline" },
      { value: table.length/2, label: "NET", kind: "net" },
      { value: table.length, label: "FAR ENDLINE", kind: "far-endline" },
    ].filter(item => inX(item.value));
    const verticalLandmarks = [
      { value: table.width/2, label: "LEFT SIDELINE", kind: "left-sideline" },
      { value: 0, label: "CENTRE LINE", kind: "centre-line" },
      { value: -table.width/2, label: "RIGHT SIDELINE", kind: "right-sideline" },
    ].filter(item => inY(item.value));
    const yGridValues = [];
    const xGridValues = [];
    for (let value = view.yReference.value + Math.ceil((view.minY-view.yReference.value)/stepM-1e-9)*stepM; value <= view.maxY+1e-6; value += stepM) yGridValues.push(value);
    for (let value = view.xReference.value + Math.ceil((view.minX-view.xReference.value)/stepM-1e-9)*stepM; value <= view.maxX+1e-6; value += stepM) xGridValues.push(value);
    const gridMarkup = `<g class="pose-observation-grid" clip-path="url(#pose-feedback-plot-clip)">
      ${xGridValues.map(value => `<line x1="${plotLeft}" x2="${plotRight}" y1="${sy(value)}" y2="${sy(value)}"/>`).join("")}
      ${yGridValues.map(value => `<line x1="${sx(value)}" x2="${sx(value)}" y1="${plotTop}" y2="${plotBottom}"/>`).join("")}
    </g>`;
    const horizontalPlacement = line => {
      const lineY = sy(line.value);
      const away = lineY < expectedY ? -1 : 1;
      return {
        numberY: Math.max(9, Math.min(viewHeight-5, lineY + away*(away < 0 ? 7 : 13))),
        labelY: Math.max(9, Math.min(viewHeight-5, lineY + away*(away < 0 ? 20 : 26))),
      };
    };
    const verticalPlacement = line => {
      const lineX = sx(line.value);
      const away = lineX < expectedX ? -1 : 1;
      return {
        numberX: Math.max(4, Math.min(viewWidth-4, lineX + away*7)),
        labelX: Math.max(8, Math.min(viewWidth-8, lineX + away*20)),
        anchor: away < 0 ? "end" : "start",
      };
    };
    const rulerNumbers = [
      ...horizontalLandmarks.flatMap(line => {
        const { numberY } = horizontalPlacement(line);
        return yGridValues.map(value => ({ x: Math.max(10, Math.min(viewWidth-10, sx(value))), y: numberY, text: Math.round(Math.abs(value-view.yReference.value)*100), anchor: "middle" }));
      }),
      ...verticalLandmarks.flatMap(line => {
        const { numberX, anchor } = verticalPlacement(line);
        return xGridValues.map(value => ({ x: numberX, y: Math.max(9, Math.min(viewHeight-5, sy(value)+3)), text: Math.round(Math.abs(value-view.xReference.value)*100), anchor }));
      }),
    ].map(item => `<text class="pose-axis-number" x="${item.x}" y="${item.y}" text-anchor="${item.anchor}">${item.text}</text>`).join("");
    const landmarkLabels = [
      ...horizontalLandmarks.map(line => {
        const { labelY } = horizontalPlacement(line);
        return `<text class="pose-landmark-label horizontal" x="${plotRight-3}" y="${labelY}">${line.label}</text>`;
      }),
      ...verticalLandmarks.map(line => {
        const { labelX } = verticalPlacement(line);
        return `<text class="pose-landmark-label vertical" transform="translate(${labelX} ${plotBottom-3}) rotate(-90)">${line.label}</text>`;
      }),
    ].join("");
    return `<div class="pose-map-shell"><svg class="pose-observation-map" viewBox="0 0 ${viewWidth} ${viewHeight}"
      data-view-width="${viewWidth}" data-view-height="${viewHeight}" data-plot-left="${plotLeft}" data-plot-top="${plotTop}"
      data-plot-width="${plotWidth}" data-plot-height="${plotHeight}" data-min-x="${view.minX}" data-max-x="${view.maxX}"
      data-min-y="${view.minY}" data-max-y="${view.maxY}" data-grid-cm="${gridCm}"
      data-reference-x="${view.xReference.value}" data-reference-y="${view.yReference.value}"
      role="img" aria-label="Zoomable equal-scale landing view. All numbers are centimetres. The translucent ellipse is the modeled 99 percent landing region. Tap the observed first-bounce position, including outside the table.">
      <defs><clipPath id="pose-feedback-plot-clip"><rect x="${plotLeft}" y="${plotTop}" width="${plotWidth}" height="${plotHeight}" rx="7"/></clipPath></defs>
      <rect class="pose-feedback-background" x="${plotLeft}" y="${plotTop}" width="${plotWidth}" height="${plotHeight}" rx="7"/>
      ${tableRect}${gridMarkup}${tableMarkings}${netMarkup}
      <ellipse class="pose-expected-region" cx="${expectedX}" cy="${expectedY}" rx="${expectedEllipse.rx}" ry="${expectedEllipse.ry}" transform="rotate(${expectedEllipse.angleDeg} ${expectedX} ${expectedY})" clip-path="url(#pose-feedback-plot-clip)"/>
      ${rulerNumbers}${landmarkLabels}
      <rect class="pose-observation-hit" x="${plotLeft}" y="${plotTop}" width="${plotWidth}" height="${plotHeight}" rx="7"/>
    </svg></div>`;
  }

  function refreshPosePlan(state, verification = false) {
    const plan = PoseCalibration.planCalibrationSequence(library.calibration.table, state.pose, state.uncertainty, {
      covariance: state.covariance, recentTargets: state.recentTargets, currentWatchGroup: state.currentWatchGroup,
      maxShots: verification ? 1 : Math.min(4, MAX_POSE_CALIBRATION_SHOTS - state.shotsFired), verification,
    });
    state.targets = plan.sequence;
    state.planStatus = plan.status;
  }

  function choosePoseTarget(state, verification = false) {
    refreshPosePlan(state, verification);
    const plannedIds = new Set(state.targets.map(target => target.id));
    const fallbacks = PoseCalibration.proposeCalibrationTargets(library.calibration.table, state.pose, state.uncertainty, {
      covariance: state.covariance, recentTargets: state.recentTargets, currentWatchGroup: state.currentWatchGroup, verification,
    }).filter(target => !plannedIds.has(target.id)).slice(0, 24);
    const ordered = [...state.targets, ...fallbacks];
    for (const target of ordered) {
      const solution = verificationShotForTarget(target, state.pose);
      if (solution) {
        const selected = { ...target, incidenceDeg: solution.incidenceDeg, shotSigmaCm: solution.shotSigmaCm, shotSolution: solution, isVerification: verification };
        state.targets = [selected];
        return selected;
      }
    }
    return null;
  }

  function poseEstimateReadyForVerification(state) {
    const tiltReady = state.pose.placement === "table" || (state.uncertainty.pitchDeg <= 1.5 && state.uncertainty.rollDeg <= 1.5);
    return state.acceptedCount >= 1 && tiltReady
      && PoseCalibration.calibrationStatus(library.calibration.table, state.pose, state.covariance, state.uncertainty).converged;
  }

  function installationSensitivityRows(target, pose) {
    const params = target?.shotSolution?.params;
    if (!params) return null;
    const dimensions = [
      { key:"x", step:.005, unit:.005 },
      { key:"y", step:.005, unit:.005 },
      { key:"yawDeg", step:.25, unit:radians(.25) },
      { key:"pitchDeg", step:.25, unit:radians(.25) },
      { key:"rollDeg", step:.25, unit:radians(.25) },
    ];
    const rows = [[],[]];
    for (const dimension of dimensions) {
      const plusPose = { ...pose, [dimension.key]: finite(pose[dimension.key],0) + dimension.step };
      const minusPose = { ...pose, [dimension.key]: finite(pose[dimension.key],0) - dimension.step };
      const plus = predictTrajectory(params, calibrationAtPose(plusPose));
      const minus = predictTrajectory(params, calibrationAtPose(minusPose));
      if (!plus?.landing || !minus?.landing) return null;
      rows[0].push((plus.landing.x-minus.landing.x)/(2*dimension.unit));
      rows[1].push((plus.landing.y-minus.landing.y)/(2*dimension.unit));
    }
    return rows;
  }

  function renderPoseCalibrationGuide() {
    const state = poseCalibrationState;
    if (!state) return;
    const target = state.currentTarget;
    const status = PoseCalibration.calibrationStatus(library.calibration.table, state.pose, state.covariance, state.uncertainty);
    const placementName = state.pose.placement === "floor" ? "Floor" : state.pose.placement === "other" ? "Other" : "Table";
    const baseHeightCm = (state.pose.z + library.calibration.tableHeight) * 100;
    const leftEdgeCm = (library.calibration.table.width / 2 - state.pose.y) * 100;
    const tableWidthCm = library.calibration.table.width * 100;
    const middleOffsetCm = leftEdgeCm - tableWidthCm/2;
    const rightEdgeOffsetCm = leftEdgeCm - tableWidthCm;
    const tableHeightCm = library.calibration.tableHeight * 100;
    const floorRangeMinCm = state.heightRangeMode === "table" ? Math.round(tableHeightCm - 30) : 0;
    const floorRangeMaxCm = Math.round(tableHeightCm + 30);
    const pitchSliderDeg = state.pose.pitchDeg > 0 ? state.pose.pitchDeg / 1.5 : state.pose.pitchDeg;
    const forwardPosition = state.pose.x < -.005 ? `${fmt(Math.abs(state.pose.x)*100,0)} cm behind back edge` : `${fmt(state.pose.x*100,0)} cm from back edge`;
    const position = `<div class="pose-result-summary"><strong>${placementName}</strong><span>${forwardPosition}</span><span>${fmt(baseHeightCm,0)} cm above floor</span><span>${signed(state.pose.pitchDeg,1)}° pitch · ${signed(state.pose.rollDeg,1)}° roll</span></div>`;
    if (state.mode === "position") {
      const tiltStatus = state.tiltMessage ? `<p class="pose-tilt-status">${escapeHtml(state.tiltMessage)}</p>` : "";
      els.poseCalibrationGuide.innerHTML = `<div class="pose-essential-controls">
          <label><span class="pose-symmetric-caption single"><span>yaw · <output>${signed(state.pose.yawDeg,0)}°</output></span></span><input type="range" min="-180" max="180" step="1" value="${state.pose.yawDeg}" data-pose-installation="yawDeg"></label>
          <label><span class="pose-symmetric-caption single"><span>pitch · <output>${signed(state.pose.pitchDeg,1)}°</output></span></span><input type="range" min="-30" max="30" step="0.5" value="${pitchSliderDeg}" data-pose-installation="pitchSliderDeg"></label>
          <label><span class="pose-symmetric-caption single"><span>roll · <output>${signed(state.pose.rollDeg,1)}°</output></span></span><input type="range" min="-20" max="20" step="0.5" value="${state.pose.rollDeg}" data-pose-installation="rollDeg"></label>
          <label><span class="pose-symmetric-caption triple"><span>left · <output>${signed(leftEdgeCm,2)} cm</output></span><span>middle · <output>${signed(middleOffsetCm,2)} cm</output></span><span>right · <output>${signed(rightEdgeOffsetCm,2)} cm</output></span></span><input type="range" min="0" max="${tableWidthCm}" step="0.25" value="${leftEdgeCm}" data-pose-installation="leftEdgeCm"></label>
          <label><span class="pose-symmetric-caption single"><span>back edge · <output>${signed(state.pose.x*100,0)} cm</output></span></span><input type="range" min="-300" max="300" step="1" value="${state.pose.x*100}" data-pose-installation="xCm"></label>
          <label><span class="pose-symmetric-caption double"><span>floor · <output>${signed(baseHeightCm,0)} cm</output></span><span>table · <output>${signed(state.pose.z*100,0)} cm</output></span></span><input type="range" min="${floorRangeMinCm}" max="${floorRangeMaxCm}" step="1" value="${baseHeightCm}" data-pose-installation="floorHeightCm"></label>
        </div>
        <div class="pose-setup-actions"><button class="button secondary pose-sensor-action" type="button" data-pose-action="measure-tilt" ${tiltCapture ? "disabled" : ""}>${tiltCapture ? "Hold still…" : "Estimate roll+pitch using phone sensors"}</button><button class="button primary" type="button" data-pose-action="start">Start calibration shots</button></div>${tiltStatus}`;
    } else if (state.mode === "ready") {
      const phase = target?.isVerification ? "Final verification" : `Calibration shot ${state.shotsFired + 1}`;
      const remaining = target?.isVerification ? "Independent check—not used to tighten the estimate." : `Pose adds about ${fmt(status.worstPoseLandingCm,1)} cm at worst; stop goal is the modeled ${fmt(status.acceptableLandingCm,1)} cm ball noise.`;
      els.poseCalibrationGuide.innerHTML = `<p class="pose-step">${phase}</p><h3>Aim for the blue target</h3><p><strong>${escapeHtml(target?.watchInstruction || "Watch the first bounce.")}</strong><br>${escapeHtml(target?.coordinateLabel || "")}<br>${remaining}</p><button class="button primary wide pose-fire-calibration" type="button" data-pose-action="fire" ${target?.shotSolution ? "" : "disabled"}>Fire calibration shot</button>${target?.shotSolution ? "" : `<p class="pose-warning">No safe shot is feasible from the current position.</p>`}`;
    } else if (state.mode === "firing") {
      els.poseCalibrationGuide.innerHTML = `<p class="pose-step">${target?.isVerification ? "Final verification" : `Calibration shot ${state.shotsFired + 1}`}</p><h3>Serving one ball…</h3><p>Watch the first bounce relative to the highlighted ${escapeHtml(target?.reference || "landmark")}.</p><button class="button primary wide" type="button" disabled>Waiting for Nova</button>`;
    } else if (state.mode === "feedback") {
      const measurementView = PoseCalibration.localMeasurementView(library.calibration.table, target, state.uncertainty, { pose: state.pose, covariance: state.covariance });
      els.poseCalibrationGuide.innerHTML = `${poseObservationMapSvg(target, measurementView)}<button class="button primary wide pose-fire-calibration" type="button" data-pose-action="fire">Fire calibration shot</button>`;
    } else {
      const result = state.verificationPassed ? "Independent verification passed." : state.confidenceLimited ? "Maximum calibration shots reached; keep the wider uncertainty in mind." : "The pose estimate has been refined.";
      els.poseCalibrationGuide.innerHTML = `<p class="pose-step">Complete</p><h3>Pose refined</h3><p>${result} Save it for playback.</p>${position}`;
    }
    const u = state.uncertainty;
    els.poseCalibrationConfidence.innerHTML = `<span>Calibration accuracy</span><strong>Pose contribution ≤ ${fmt(status.worstPoseLandingCm,1)} cm · modeled ball noise ${fmt(status.acceptableLandingCm,1)} cm</strong><small>Position: ±${fmt(u.xCm,1)} cm / ±${fmt(u.yCm,1)} cm · yaw ±${fmt(u.yawDeg,1)}° · pitch ±${fmt(u.pitchDeg,1)}° · roll ±${fmt(u.rollDeg,1)}°. The process stops when further pose precision would be hidden by normal landing dispersion.</small>`;
    const verificationActive = ["ready", "firing", "feedback"].includes(state.mode);
    els.poseCalibrationConfidence.hidden = verificationActive || state.mode === "position";
    els.savePoseCalibrationBtn.parentElement.hidden = verificationActive || state.mode === "position";
    els.savePoseCalibrationBtn.textContent = state.verificationPassed ? "Save calibrated pose" : "Save position";
    els.savePoseCalibrationBtn.disabled = state.mode === "firing" || state.mode === "feedback";
  }

  function renderPoseCalibration() {
    els.poseCalibrationTitle.textContent = poseCalibrationState?.mode === "position"
      ? "Robot placement"
      : poseCalibrationState?.mode === "feedback" ? "Mark the first bounce" : "Calibrate robot pose";
    els.poseCalibrationDialog.classList.toggle("pose-feedback-mode", poseCalibrationState?.mode === "feedback");
    els.poseCalibrationDialog.classList.toggle("pose-position-mode", poseCalibrationState?.mode === "position");
    renderPoseCalibrationTable();
    renderPoseCalibrationSide();
    renderPoseCalibrationGuide();
    setPoseCalibrationView(poseCalibrationView);
  }

  function beginPoseCalibrationForPlacement(placement) {
    initializePoseCalibration();
    poseCalibrationState.pose.placement = ["table", "floor", "other"].includes(placement) ? placement : "table";
    poseCalibrationState.heightRangeMode = placement === "table" ? "table" : "ground";
    if (placement === "table") poseCalibrationState.pose = {
      ...poseCalibrationState.pose,
      x: 0, y: 0, z: 0, yawDeg: 0, pitchDeg: 0, rollDeg: 0, placement: "table",
    };
    if (placement === "floor") {
      poseCalibrationState.pose.z = -library.calibration.tableHeight;
      if (poseCalibrationState.pose.x >= -.05) poseCalibrationState.pose.x = -.55;
    }
    if (placement === "other" && Math.abs(poseCalibrationState.pose.z) < .001) {
      poseCalibrationState.pose.z = -.31;
      if (poseCalibrationState.pose.x >= -.05) poseCalibrationState.pose.x = -.55;
    }
    poseCalibrationState.tiltPriorSigma = placement === "table" ? { pitchDeg:.5, rollDeg:.5 } : { pitchDeg:3, rollDeg:3 };
    poseCalibrationState.uncertainty = posePriorUncertainty(poseCalibrationState);
    poseCalibrationState.covariance = PoseCalibration.covarianceFromUncertainty(poseCalibrationState.uncertainty);
    poseCalibrationView = placement === "table" ? "top" : "side";
    renderPoseCalibration();
    els.poseCalibrationDialog.showModal();
  }

  function openPoseCalibration() {
    els.placementChoiceDialog.showModal();
  }

  function closePoseCalibration() {
    stopTiltCapture();
    poseCalibrationDrag = null;
    poseMeasurementGesture = null;
    poseCalibrationState = null;
    els.poseCalibrationDialog.close();
  }

  function resetPoseVerificationAfterManualMove() {
    const state = poseCalibrationState;
    if (!state) return;
    state.uncertainty = posePriorUncertainty(state);
    state.covariance = PoseCalibration.covarianceFromUncertainty(state.uncertainty);
    const plan = PoseCalibration.planCalibrationSequence(library.calibration.table, state.pose, state.uncertainty, { covariance: state.covariance, maxShots: 4 });
    state.targets = plan.sequence;
    state.planStatus = plan.status;
    state.currentTarget = null;
    state.mode = "position";
    state.observations = [];
    state.landingMarks = [];
    state.recentTargets = [];
    state.shotsFired = 0;
    state.acceptedCount = 0;
    state.currentWatchGroup = null;
    state.verificationAttempted = false;
    state.verificationPassed = false;
    state.confidenceLimited = false;
    state.manuallyMoved = true;
    state.measurementViewport = null;
  }

  function poseSvgEventPoint(event) {
    const svg = els.poseCalibrationTableSvg;
    const rect = svg.getBoundingClientRect();
    const scale = Math.min(rect.width / 700, rect.height / 420);
    const offsetX = (rect.width - 700 * scale) / 2;
    const offsetY = (rect.height - 420 * scale) / 2;
    return { x: (event.clientX - rect.left - offsetX) / scale, y: (event.clientY - rect.top - offsetY) / scale };
  }

  function beginPoseCalibrationDrag(event) {
    if (!poseCalibrationState || poseCalibrationState.mode === "firing" || poseCalibrationState.mode === "feedback") return;
    const control = event.target.closest("[data-pose-drag]");
    if (!control) return;
    poseCalibrationDrag = { kind: control.dataset.poseDrag, pointerId: event.pointerId };
    els.poseCalibrationTableSvg.setPointerCapture?.(event.pointerId);
    event.preventDefault();
  }

  function updatePoseCalibrationDrag(event) {
    if (!poseCalibrationDrag || poseCalibrationDrag.pointerId !== event.pointerId || !poseCalibrationState) return;
    const point = poseSvgEventPoint(event);
    if (poseCalibrationDrag.kind === "position") {
      poseCalibrationState.pose = poseFromTablePoint(point, poseCalibrationState.pose);
    } else {
      const robot = poseTablePoint(poseCalibrationState.pose);
      poseCalibrationState.pose.yawDeg = clamp(degrees(Math.atan2(-(point.y - robot.y), point.x - robot.x)), -180, 180, 0);
    }
    resetPoseVerificationAfterManualMove();
    renderPoseCalibration();
  }

  function endPoseCalibrationDrag(event) {
    if (poseCalibrationDrag?.pointerId !== event.pointerId) return;
    poseCalibrationDrag = null;
    els.poseCalibrationTableSvg.releasePointerCapture?.(event.pointerId);
  }

  function poseSideSvgEventPoint(event) {
    const svg = els.poseCalibrationSideSvg;
    const rect = svg.getBoundingClientRect();
    return { x: (event.clientX - rect.left) / rect.width * 700, y: (event.clientY - rect.top) / rect.height * 260 };
  }

  function beginPoseSideDrag(event) {
    if (!poseCalibrationState || poseCalibrationState.mode !== "position") return;
    const control = event.target.closest("[data-pose-side-drag]");
    if (!control) return;
    poseCalibrationDrag = { kind: `side-${control.dataset.poseSideDrag}`, pointerId: event.pointerId };
    els.poseCalibrationSideSvg.setPointerCapture?.(event.pointerId);
    event.preventDefault();
  }

  function updatePoseSideDrag(event) {
    if (!poseCalibrationDrag?.kind?.startsWith("side-") || poseCalibrationDrag.pointerId !== event.pointerId || !poseCalibrationState) return;
    const point = poseSideSvgEventPoint(event);
    const transform = poseCalibrationState.sideTransform;
    if (!transform) return;
    if (poseCalibrationDrag.kind === "side-position") {
      poseCalibrationState.pose.x = clamp(transform.minX + (point.x-transform.view.left)/(transform.view.right-transform.view.left)*(transform.maxX-transform.minX), -3.5, 4.2, poseCalibrationState.pose.x);
      poseCalibrationState.pose.z = clamp(transform.maxZ - (point.y-transform.view.top)/(transform.view.bottom-transform.view.top)*(transform.maxZ-transform.minZ), -1.5, 1.2, poseCalibrationState.pose.z);
      const floorHeight = poseCalibrationState.pose.z + library.calibration.tableHeight;
      if ((poseCalibrationState.pose.placement === "floor" && Math.abs(floorHeight) > .01)
        || (poseCalibrationState.pose.placement === "table" && Math.abs(poseCalibrationState.pose.z) > .01)) poseCalibrationState.pose.placement = "other";
    } else {
      const robotX = transform.sx(poseCalibrationState.pose.x), robotY = transform.sy(poseCalibrationState.pose.z);
      poseCalibrationState.pose.pitchDeg = clamp(degrees(Math.atan2(-(point.y-robotY), point.x-robotX)), -30, 45, poseCalibrationState.pose.pitchDeg);
      poseCalibrationState.tiltPriorSigma = { pitchDeg: 3, rollDeg: 3 };
    }
    resetPoseVerificationAfterManualMove();
    renderPoseCalibration();
  }

  function endPoseSideDrag(event) {
    if (poseCalibrationDrag?.pointerId !== event.pointerId) return;
    poseCalibrationDrag = null;
    els.poseCalibrationSideSvg.releasePointerCapture?.(event.pointerId);
  }

  function setPoseInstallationValue(key, value) {
    if (!poseCalibrationState || poseCalibrationState.mode !== "position") return;
    if (key === "xCm") poseCalibrationState.pose.x = clamp(value / 100, -3, 3.1, poseCalibrationState.pose.x);
    if (key === "yCm") poseCalibrationState.pose.y = clamp(value / 100, -2, 2, poseCalibrationState.pose.y);
    if (key === "leftEdgeCm") poseCalibrationState.pose.y = clamp(library.calibration.table.width / 2 - value / 100, -library.calibration.table.width/2, library.calibration.table.width/2, poseCalibrationState.pose.y);
    if (key === "floorHeightCm") {
      poseCalibrationState.pose.z = clamp(value / 100 - library.calibration.tableHeight, -1.5, 1.2, poseCalibrationState.pose.z);
      if ((poseCalibrationState.pose.placement === "floor" && Math.abs(value) > 1)
        || (poseCalibrationState.pose.placement === "table" && Math.abs(value - library.calibration.tableHeight*100) > 1)) poseCalibrationState.pose.placement = "other";
    }
    if (key === "pitchDeg") poseCalibrationState.pose.pitchDeg = clamp(value, -30, 45, poseCalibrationState.pose.pitchDeg);
    if (key === "pitchSliderDeg") poseCalibrationState.pose.pitchDeg = clamp(value > 0 ? value * 1.5 : value, -30, 45, poseCalibrationState.pose.pitchDeg);
    if (key === "rollDeg") poseCalibrationState.pose.rollDeg = clamp(value, -20, 20, poseCalibrationState.pose.rollDeg);
    if (key === "yawDeg") poseCalibrationState.pose.yawDeg = clamp(value, -180, 180, poseCalibrationState.pose.yawDeg);
    if (key === "pitchDeg" || key === "pitchSliderDeg" || key === "rollDeg") poseCalibrationState.tiltPriorSigma = { pitchDeg: 3, rollDeg: 3 };
    resetPoseVerificationAfterManualMove();
    renderPoseCalibration();
  }

  function median(values) {
    const sorted = values.filter(Number.isFinite).sort((a,b) => a-b);
    if (!sorted.length) return NaN;
    const middle = Math.floor(sorted.length/2);
    return sorted.length % 2 ? sorted[middle] : (sorted[middle-1] + sorted[middle]) / 2;
  }

  function stopTiltCapture() {
    if (!tiltCapture) return;
    window.removeEventListener("devicemotion", tiltCapture.handler);
    clearTimeout(tiltCapture.timer);
    tiltCapture = null;
  }

  function normalizedMotionAxes(acceleration) {
    let x = finite(acceleration?.x, NaN), y = finite(acceleration?.y, NaN), z = finite(acceleration?.z, NaN);
    const angle = Number(screen.orientation?.angle || window.orientation || 0);
    if (angle === 90) [x,y] = [-y,x];
    else if (angle === 180 || angle === -180) [x,y] = [-x,-y];
    else if (angle === 270 || angle === -90) [x,y] = [y,-x];
    return { x, y, z };
  }

  async function capturePhoneTilt() {
    if (!poseCalibrationState || tiltCapture) return;
    try {
      if (typeof DeviceMotionEvent !== "undefined" && typeof DeviceMotionEvent.requestPermission === "function") {
        const permission = await DeviceMotionEvent.requestPermission();
        if (permission !== "granted") throw new Error("Motion access was not granted. Use the sliders instead.");
      }
      if (typeof DeviceMotionEvent === "undefined") throw new Error("Motion sensors are not available in this browser. Use the sliders instead.");
      const samples = [];
      const handler = event => {
        const a = normalizedMotionAxes(event.accelerationIncludingGravity);
        if (![a.x,a.y,a.z].every(Number.isFinite)) return;
        const magnitude = Math.hypot(a.x,a.y,a.z);
        const rotation = event.rotationRate;
        const rotationMagnitude = rotation && [rotation.alpha,rotation.beta,rotation.gamma].some(value => Number.isFinite(Number(value)))
          ? Math.hypot(finite(rotation.alpha,0), finite(rotation.beta,0), finite(rotation.gamma,0)) : 0;
        if (magnitude < 7.5 || magnitude > 12 || rotationMagnitude > 3.5) return;
        samples.push({ ...a, magnitude, rotationMagnitude });
      };
      tiltCapture = { handler, timer: null };
      poseCalibrationState.tiltMessage = "Place the phone screen-up on the robot, with its top edge pointing forward, and keep it still.";
      window.addEventListener("devicemotion", handler);
      renderPoseCalibration();
      tiltCapture.timer = setTimeout(() => {
        window.removeEventListener("devicemotion", handler);
        tiltCapture = null;
        const centre = { x: median(samples.map(s=>s.x)), y: median(samples.map(s=>s.y)), z: median(samples.map(s=>s.z)) };
        const residuals = samples.map(sample => Math.hypot(sample.x-centre.x, sample.y-centre.y, sample.z-centre.z));
        const residualMedian = median(residuals);
        const mad = median(residuals.map(value => Math.abs(value-residualMedian)));
        const limit = residualMedian + Math.max(.08, 3.5 * mad);
        const retained = samples.filter((_,index) => residuals[index] <= limit);
        if (retained.length < 12) {
          poseCalibrationState.tiltMessage = "Not enough still sensor data. Keep the phone steady and try again, or use the sliders.";
        } else {
          let x = median(retained.map(s=>s.x)), y = median(retained.map(s=>s.y)), z = median(retained.map(s=>s.z));
          if (z < 0) { x = -x; y = -y; z = -z; }
          poseCalibrationState.pose.pitchDeg = clamp(degrees(Math.atan2(-y, Math.hypot(x,z))), -30, 45, 0);
          poseCalibrationState.pose.rollDeg = clamp(degrees(Math.atan2(x, z)), -20, 20, 0);
          const spread = median(retained.map(sample => Math.hypot(sample.x-x,sample.y-y,sample.z-z)));
          const angleSigmaDeg = clamp(degrees(Math.atan2(Math.max(.01,spread), 9.80665)), .25, 3, 1);
          poseCalibrationState.tiltPriorSigma = { pitchDeg: angleSigmaDeg, rollDeg: angleSigmaDeg };
          poseCalibrationState.tiltMessage = `Phone estimate applied as a prior: pitch ${signed(poseCalibrationState.pose.pitchDeg,1)}°, roll ${signed(poseCalibrationState.pose.rollDeg,1)}° (${retained.length} still samples; spread ${fmt(spread,2)} m/s²).`;
          resetPoseVerificationAfterManualMove();
        }
        renderPoseCalibration();
      }, 2500);
    } catch (error) {
      stopTiltCapture();
      poseCalibrationState.tiltMessage = error?.message || "Could not read the phone sensors. Use the sliders instead.";
      renderPoseCalibration();
    }
  }

  function startPoseVerification() {
    if (!poseCalibrationState) return;
    poseCalibrationState.uncertainty = posePriorUncertainty(poseCalibrationState);
    poseCalibrationState.covariance = PoseCalibration.covarianceFromUncertainty(poseCalibrationState.uncertainty);
    poseCalibrationState.recentTargets = [];
    poseCalibrationState.shotsFired = 0;
    poseCalibrationState.acceptedCount = 0;
    poseCalibrationState.currentWatchGroup = null;
    poseCalibrationState.verificationAttempted = false;
    poseCalibrationState.currentTarget = choosePoseTarget(poseCalibrationState, false);
    poseCalibrationState.mode = "ready";
    poseCalibrationState.observations = [];
    poseCalibrationState.landingMarks = [];
    renderPoseCalibration();
  }

  async function fireCurrentPoseVerification() {
    const state = poseCalibrationState;
    const target = state?.currentTarget;
    const solution = target?.shotSolution;
    if (!state || !target || !solution) { toast("This verification target is not feasible from the current position."); return; }
    state.mode = "firing";
    renderPoseCalibration();
    await runCalibrationTestShot(solution.params, `${target.label} verification`, () => {
      if (!poseCalibrationState) return;
      poseCalibrationState.mode = "feedback";
      renderPoseCalibration();
    });
    if (poseCalibrationState?.mode === "firing" && !calibrationTestRunning) {
      poseCalibrationState.mode = "ready";
      renderPoseCalibration();
    }
  }

  function finishPoseObservation(observation) {
    const state = poseCalibrationState;
    if (!state || state.mode !== "feedback") return;
    const target = state.currentTarget;
    const hasMeasurement = observation.longitudinalErrorCm != null || observation.lateralErrorCm != null;
    const normalizedComponents = [];
    if (observation.longitudinalErrorCm != null) normalizedComponents.push(observation.longitudinalErrorCm / Math.hypot(observation.shotSigmaCm, observation.humanSigmaLongitudinalCm));
    if (observation.lateralErrorCm != null) normalizedComponents.push(observation.lateralErrorCm / Math.hypot(observation.shotSigmaCm, observation.humanSigmaLateralCm));
    const verificationZ = normalizedComponents.length ? Math.sqrt(normalizedComponents.reduce((sum, value) => sum + value * value, 0) / normalizedComponents.length) : Infinity;
    let estimate = null;
    if (target.isVerification && hasMeasurement && verificationZ <= 2) {
      state.verificationPassed = true;
      observation.accepted = true;
    } else {
      observation.sensitivityRows = installationSensitivityRows(target, state.pose);
      estimate = PoseCalibration.estimatePoseObservation(state.pose, state.covariance, observation, state.uncertainty);
      observation.accepted = estimate.accepted;
      observation.downweighted = estimate.downweighted;
      if (estimate.accepted) {
        state.pose = estimate.correctedPose;
        state.covariance = estimate.covariance;
        state.uncertainty = estimate.uncertainty;
        state.acceptedCount += 1;
      }
      if (target.isVerification) state.verificationAttempted = false;
    }
    state.observations.push(observation);
    if (hasMeasurement) state.landingMarks.push({
      x: target.x + (observation.longitudinalErrorCm || 0) / 100,
      y: target.y + (observation.lateralErrorCm || 0) / 100,
      targetId: target.id,
    });
    state.shotsFired += 1;
    state.recentTargets.push({ id: target.id, x: target.x, y: target.y, watchGroup: target.watchGroup });
    state.currentWatchGroup = target.watchGroup;
    if (state.verificationPassed) {
      state.mode = "complete";
    } else if (state.shotsFired >= MAX_POSE_CALIBRATION_SHOTS) {
      state.confidenceLimited = true;
      state.mode = "complete";
    } else {
      const shouldVerify = !state.verificationAttempted && poseEstimateReadyForVerification(state);
      if (shouldVerify) state.verificationAttempted = true;
      state.currentTarget = choosePoseTarget(state, shouldVerify);
      state.mode = state.currentTarget ? "ready" : "complete";
      if (!state.currentTarget) state.confidenceLimited = true;
    }
    renderPoseCalibration();
  }

  function recordPoseObservationFromMap(event, svg) {
    const state = poseCalibrationState;
    const target = state?.currentTarget;
    if (!state || state.mode !== "feedback" || !target) return;
    const mapped = poseMapPhysicalPoint(event, svg);
    if (!mapped?.inside) return;
    const { actual, scale, plotWidth, maxY, minY } = mapped;
    const table = library.calibration.table;
    const cmPerCssPixel = (maxY - minY) * 100 / (plotWidth * scale);
    const measurement = PoseCalibration.feedbackMeasurementNoise(table, actual, {
      gridCm: finite(svg.dataset.gridCm, 10), pointerSigmaCm: Math.max(1.5, cmPerCssPixel * 5),
      longitudinalGridOriginM: finite(svg.dataset.referenceX, 0), lateralGridOriginM: finite(svg.dataset.referenceY, -table.width/2),
    });
    const outside = measurement.outsideLongitudinal || measurement.outsideLateral;
    finishPoseObservation({
      targetId: target.id, kind: "table", quality: outside ? "outside-tap" : "tap", targetX: target.x, targetY: target.y,
      longitudinalErrorCm: (actual.x - target.x) * 100,
      lateralErrorCm: (actual.y - target.y) * 100,
      humanSigmaLongitudinalCm: measurement.longitudinalSigmaCm,
      humanSigmaLateralCm: measurement.lateralSigmaCm,
      outsideLongitudinal: measurement.outsideLongitudinal,
      outsideLateral: measurement.outsideLateral,
      shotSigmaCm: target.shotSigmaCm,
    });
  }

  function poseMapPhysicalPoint(event, svg) {
    if (!svg) return null;
    const rect = svg.getBoundingClientRect();
    const viewWidth = finite(svg.dataset.viewWidth, 360);
    const viewHeight = finite(svg.dataset.viewHeight, 460);
    const scale = Math.min(rect.width / viewWidth, rect.height / viewHeight);
    const point = { x: (event.clientX - rect.left - (rect.width-viewWidth*scale)/2) / scale, y: (event.clientY - rect.top - (rect.height-viewHeight*scale)/2) / scale };
    const plotLeft = finite(svg.dataset.plotLeft, 28);
    const plotTop = finite(svg.dataset.plotTop, 11);
    const plotWidth = finite(svg.dataset.plotWidth, 304);
    const plotHeight = finite(svg.dataset.plotHeight, 438);
    const minX = finite(svg.dataset.minX, 0);
    const maxX = finite(svg.dataset.maxX, library.calibration.table.length);
    const minY = finite(svg.dataset.minY, -library.calibration.table.width/2);
    const maxY = finite(svg.dataset.maxY, library.calibration.table.width/2);
    const actual = {
      x: maxX - (point.y - plotTop) / plotHeight * (maxX - minX),
      y: maxY - (point.x - plotLeft) / plotWidth * (maxY - minY),
    };
    return {
      actual, scale, plotWidth, plotHeight, minX, maxX, minY, maxY,
      inside: point.x >= plotLeft && point.x <= plotLeft+plotWidth && point.y >= plotTop && point.y <= plotTop+plotHeight,
    };
  }

  function changePoseMeasurementZoom(factor, anchor = null) {
    const state = poseCalibrationState;
    const target = state?.currentTarget;
    const viewport = state?.measurementViewport;
    if (!state || state.mode !== "feedback" || !target || !viewport) return;
    const oldZoom = viewport.zoom;
    const newZoom = clamp(oldZoom * factor, .5, 6, oldZoom);
    if (anchor) {
      const ratio = oldZoom / newZoom;
      viewport.centerX = anchor.x - (anchor.x-viewport.centerX) * ratio;
      viewport.centerY = anchor.y - (anchor.y-viewport.centerY) * ratio;
    }
    viewport.zoom = newZoom;
    renderPoseCalibrationGuide();
  }

  function rebasePoseMeasurementGesture() {
    if (!poseMeasurementGesture || !poseCalibrationState?.measurementViewport) return;
    const points = [...poseMeasurementGesture.points.values()];
    poseMeasurementGesture.startViewport = { ...poseCalibrationState.measurementViewport };
    poseMeasurementGesture.startPoints = points.map(point => ({ ...point }));
    if (points.length >= 2) {
      poseMeasurementGesture.startDistance = Math.hypot(points[1].x-points[0].x, points[1].y-points[0].y);
      poseMeasurementGesture.startMidpoint = { x: (points[0].x+points[1].x)/2, y: (points[0].y+points[1].y)/2 };
    }
  }

  function beginPoseMeasurementGesture(event, svg) {
    if (!poseCalibrationState || poseCalibrationState.mode !== "feedback") return;
    if (!poseMeasurementGesture) poseMeasurementGesture = { points: new Map(), origins: new Map(), maxMovement: 0, hadMultiple: false };
    const point = { x: event.clientX, y: event.clientY };
    poseMeasurementGesture.points.set(event.pointerId, point);
    poseMeasurementGesture.origins.set(event.pointerId, point);
    if (poseMeasurementGesture.points.size > 1) poseMeasurementGesture.hadMultiple = true;
    els.poseCalibrationGuide.setPointerCapture?.(event.pointerId);
    rebasePoseMeasurementGesture();
    event.preventDefault();
  }

  function updatePoseMeasurementGesture(event) {
    const gesture = poseMeasurementGesture;
    const viewport = poseCalibrationState?.measurementViewport;
    if (!gesture?.points.has(event.pointerId) || !viewport) return;
    gesture.points.set(event.pointerId, { x:event.clientX, y:event.clientY });
    const origin = gesture.origins.get(event.pointerId);
    gesture.maxMovement = Math.max(gesture.maxMovement, Math.hypot(event.clientX-origin.x,event.clientY-origin.y));
    const svg = els.poseCalibrationGuide.querySelector(".pose-observation-map");
    if (!svg) return;
    const rect = svg.getBoundingClientRect();
    const scale = Math.min(rect.width/finite(svg.dataset.viewWidth,360), rect.height/finite(svg.dataset.viewHeight,460));
    const cssPlotWidth = finite(svg.dataset.plotWidth,304) * scale;
    const cssPlotHeight = finite(svg.dataset.plotHeight,438) * scale;
    const points = [...gesture.points.values()];
    const start = gesture.startViewport;
    const startLongitudinalSpan = start.baseLongitudinalSpan / start.zoom;
    const startLateralSpan = start.baseLateralSpan / start.zoom;
    if (points.length >= 2) {
      const distance = Math.max(10, Math.hypot(points[1].x-points[0].x,points[1].y-points[0].y));
      const midpoint = { x:(points[0].x+points[1].x)/2, y:(points[0].y+points[1].y)/2 };
      viewport.zoom = clamp(start.zoom * distance/Math.max(10,gesture.startDistance), .5, 6, start.zoom);
      viewport.centerY = start.centerY + (midpoint.x-gesture.startMidpoint.x) * startLateralSpan/cssPlotWidth;
      viewport.centerX = start.centerX + (midpoint.y-gesture.startMidpoint.y) * startLongitudinalSpan/cssPlotHeight;
    } else {
      viewport.centerY = start.centerY + (points[0].x-gesture.startPoints[0].x) * startLateralSpan/cssPlotWidth;
      viewport.centerX = start.centerX + (points[0].y-gesture.startPoints[0].y) * startLongitudinalSpan/cssPlotHeight;
    }
    const table = library.calibration.table;
    viewport.centerX = clamp(viewport.centerX, -1.5, table.length+1.5, start.centerX);
    viewport.centerY = clamp(viewport.centerY, -table.width/2-1.5, table.width/2+1.5, start.centerY);
    renderPoseCalibrationGuide();
    event.preventDefault();
  }

  function endPoseMeasurementGesture(event) {
    const gesture = poseMeasurementGesture;
    if (!gesture?.points.has(event.pointerId)) return;
    gesture.points.delete(event.pointerId);
    els.poseCalibrationGuide.releasePointerCapture?.(event.pointerId);
    if (gesture.points.size) {
      rebasePoseMeasurementGesture();
    } else {
      const isTap = !gesture.hadMultiple && gesture.maxMovement < 6 && event.type !== "pointercancel";
      poseMeasurementGesture = null;
      if (isTap) recordPoseObservationFromMap(event, els.poseCalibrationGuide.querySelector(".pose-observation-map"));
    }
    event.preventDefault();
  }

  function zoomPoseMeasurementWithWheel(event, svg) {
    const mapped = poseMapPhysicalPoint(event, svg);
    if (!mapped?.inside) return;
    changePoseMeasurementZoom(Math.exp(-event.deltaY*.002), mapped.actual);
    event.preventDefault();
  }

  function savePoseCalibration() {
    const state = poseCalibrationState;
    if (!state) return;
    const now = new Date().toISOString();
    library.calibration.pose = { ...state.pose };
    library.calibration.poseSession = PoseCalibration.sanitizeSession({
      ...currentPoseSession(), pose: state.pose, uncertainty: state.uncertainty, covariance: state.covariance,
      updatedAt: now, verifiedAt: state.verificationPassed ? now : null,
      observations: state.observations,
    }, state.pose);
    poseStaleAcknowledged = state.verificationPassed;
    liveTuningCache.clear(); shotVariationCache.clear();
    saveLibrary(); renderCalibration(); renderRunPage();
    closePoseCalibration();
    toast(state.verificationPassed ? "Calibrated robot pose saved" : state.confidenceLimited ? "Robot position saved with limited confidence" : "Robot position saved");
  }

  function renderCalibration() {
    const c = library.calibration;
    els.rotationTypeInput.value = String(c.rotationType);
    els.gravityInput.value = c.gravity;
    els.ballMassInput.value = c.physics.ballMassKg * 1000;
    els.airTemperatureInput.value = c.physics.airTemperatureC;
    els.airPressureInput.value = c.physics.airPressureKpa;
    els.windXInput.value = c.physics.wind.x;
    els.windYInput.value = c.physics.wind.y;
    els.windZInput.value = c.physics.wind.z;
    els.dragScaleInput.value = c.physics.dragScale;
    els.magnusScaleInput.value = c.physics.magnusScale;
    els.airGasConstantInput.value = c.physics.dryAirGasConstant;
    els.sutherlandMu0Input.value = c.physics.sutherlandMu0;
    els.sutherlandT0Input.value = c.physics.sutherlandT0;
    els.sutherlandSInput.value = c.physics.sutherlandS;
    els.timeStepInput.value = c.timeStep;
    els.maxFlightInput.value = c.maxFlightTime;
    els.rawAtZeroSpeedInput.value = c.nova.rawAtZeroSpeedLevel;
    els.rawPerSpeedInput.value = c.nova.rawPerSpeedLevel;
    els.rawDeltaPerSpinInput.value = c.nova.rawDeltaPerSpinLevel;
    els.upDownAtZeroInput.value = c.nova.upDownAtZeroDeg;
    els.upDownPerDegreeInput.value = c.nova.upDownPerDegree;
    els.yawPerPlacementInput.value = c.nova.yawDegreesPerPlacement;
    els.testSpeedInput.value = c.testShot.speedMps;
    els.testSpinInput.value = c.testShot.spinRps;
    els.testElevationInput.value = c.testShot.elevationDeg;
    els.testAimInput.value = c.testShot.aimDeg;
    els.tableLengthInput.value = c.table.length;
    els.tableWidthInput.value = c.table.width;
    els.netHeightInput.value = c.table.netHeight;
    els.ballDiameterInput.value = c.physics.ballDiameterM;
    renderGuidedCalibration();
    renderNovaScaleTable();
    renderPhysicsReadouts();
    renderAerodynamicTables();
    renderCalibrationGraphics();
    renderCalibrationTestShotPanel();
    renderTableDimensionGraphic();
  }

  function renderPhysicsReadouts() {
    const air = airProperties();
    els.physicsReadouts.innerHTML = `
      <div><span>Dry-air density</span><strong>${fmt(air.density,4)} kg/m³</strong></div>
      <div><span>Dynamic viscosity</span><strong>${air.dynamicViscosity.toExponential(4)} Pa·s</strong></div>
      <div><span>Kinematic viscosity</span><strong>${air.kinematicViscosity.toExponential(4)} m²/s</strong></div>
      <div><span>Ball mass</span><strong>${fmt(library.calibration.physics.ballMassKg * 1000,2)} g</strong></div>`;
  }

  function renderAerodynamicTables() {
    const dragRows = dragCoefficientModel().map(row => `
      <tr>
        <th>${fmt(row.speed,1)} m/s</th>
        <td>${row.spinRatio.map(value => fmt(value,2)).join(", ")}</td>
        <td>${row.cd.map(value => fmt(value,2)).join(", ")}</td>
      </tr>`).join("");
    const magnusRows = magnusCoefficientModel().map(row => `
      <tr>
        <th>${fmt(row.speed,1)} m/s</th>
        <td>${row.m.toExponential(3)}</td>
        <td>${fmt(row.s,4)}</td>
        <td>${fmt(row.omegaBreak,0)}</td>
        <td>${row.a.toExponential(3)}</td>
        <td>${row.b.toExponential(3)}</td>
        <td>${fmt(row.c,4)}</td>
      </tr>`).join("");
    els.aeroCoefficientTables.innerHTML = `
      <h4>Drag coefficient C<sub>D</sub></h4>
      <div class="coefficient-table-wrap">
        <table class="coefficient-table">
          <thead><tr><th>Reference speed</th><th>Spin-ratio breakpoints</th><th>C<sub>D</sub> values</th></tr></thead>
          <tbody>${dragRows}</tbody>
        </table>
      </div>
      <h4>Magnus coefficient C<sub>M</sub></h4>
      <div class="coefficient-table-wrap">
        <table class="coefficient-table magnus-table">
          <thead><tr><th>Speed</th><th>m</th><th>s</th><th>ω break</th><th>a</th><th>b</th><th>c</th></tr></thead>
          <tbody>${magnusRows}</tbody>
        </table>
      </div>`;

    const prediction = predictTrajectory(library.calibration.testShot);
    const d = prediction.diagnostics.initial;
    els.aeroDiagnostics.innerHTML = `
      <h4>Current test-shot launch diagnostics</h4>
      <dl>
        <div><dt>Reynolds number</dt><dd>${fmt(d.reynolds,0)}</dd></div>
        <div><dt>Spin ratio</dt><dd>${fmt(d.spinRatio,3)}</dd></div>
        <div><dt>Drag coefficient</dt><dd>${fmt(d.dragCoefficient,4)}</dd></div>
        <div><dt>Magnus coefficient</dt><dd>${fmt(d.magnusCoefficient,4)}</dd></div>
        <div><dt>Relative air speed</dt><dd>${fmt(d.speed,3)} m/s</dd></div>
        <div><dt>Angular speed</dt><dd>${fmt(d.omegaMagnitude,1)} rad/s</dd></div>
      </dl>`;
  }

  function renderNovaScaleTable() {
    const nova = library.calibration.nova;
    const speedModel = LaunchModel.sanitizeLinearModel(nova.speedModel);
    if (els.linearSpeedModelReadout) {
      const range = LaunchModel.calibratedSpeedRange(speedModel);
      els.linearSpeedModelReadout.innerHTML = `<strong>Global speed line:</strong> v = ${fmt(speedModel.interceptMps,6)} + ${fmt(speedModel.slopeMpsPerRaw,9)} × raw m/s. ${range ? `Measured calibration range ${Math.round(speedModel.calibratedRawMin)}–${Math.round(speedModel.calibratedRawMax)} raw (${fmt(range.minMps,2)}–${fmt(range.maxMps,2)} m/s); outside it the same line is extrapolated.` : ""}`;
    }
    els.novaScaleTableBody.replaceChildren();
    nova.spinsightCurve.forEach((point, index) => {
      const raw = LaunchModel.rawFromLevel(point.level, nova);
      const speedMps = LaunchModel.exitSpeedFromRaw(raw, speedModel);
      const row = document.createElement("tr");
      if (point.estimated) row.classList.add("estimated-row");
      row.innerHTML = `
        <th>${fmt(point.level,1)}${point.estimated ? `<small>estimated spin capacity</small>` : ""}</th>
        <td><strong>${fmt(speedMps,2)} m/s</strong><small>${fmt(speedMps * 3.6,1)} km/h · raw ${Math.round(raw)}</small></td>
        <td><input data-nova-index="${index}" data-nova-field="maxSpinSetting" type="number" min="0" max="10" step=".1" value="${point.maxSpinSetting}"></td>
        <td><span class="table-input-unit"><input data-nova-index="${index}" data-nova-field="maxSpinRps" type="number" min="0" max="200" step=".1" value="${point.maxSpinRps}"><small>rps</small></span></td>`;
      els.novaScaleTableBody.appendChild(row);
    });
  }
  function renderCalibrationGraphics() {
    const c = library.calibration;
    const p = predictTrajectory(c.testShot, c);
    calibrationViewTransform = metricTransform(760, 470, topBounds(p, c, .34), 30);
    const tr = calibrationViewTransform;
    const table = c.table;
    const rx = tr.sx(c.pose.x), ry = tr.sy(c.pose.y);
    const arrowLength = Math.max(42, tr.scale * .32);
    const yaw = radians(c.pose.yawDeg);
    const ax = rx + Math.cos(yaw) * arrowLength;
    const ay = ry - Math.sin(yaw) * arrowLength;
    const color = p.status === "table" ? "#55c98c" : p.status === "net" ? "#e76a73" : "#e4b85c";
    const path = p.points.map((point,index) => `${index ? "L" : "M"} ${fmt(tr.sx(point.x),2)} ${fmt(tr.sy(point.y),2)}`).join(" ");

    els.poseSvg.innerHTML = `
      <rect x="${tr.sx(0)}" y="${tr.sy(table.width/2)}" width="${tr.sx(table.length)-tr.sx(0)}" height="${tr.sy(-table.width/2)-tr.sy(table.width/2)}" rx="6" fill="#173e58" stroke="#83a6bd" stroke-width="3"/>
      <line x1="${tr.sx(table.length/2)}" y1="${tr.sy(table.width/2)}" x2="${tr.sx(table.length/2)}" y2="${tr.sy(-table.width/2)}" stroke="#d7dee7" stroke-width="4"/>
      <text x="${tr.sx(.05)}" y="${tr.sy(table.width/2)-9}" fill="#9fb0c2" font-size="13">Near edge · X = 0</text>
      <path d="${path}" fill="none" stroke="${color}" stroke-width="4"/>
      ${p.landing ? `<circle cx="${tr.sx(p.landing.x)}" cy="${tr.sy(p.landing.y)}" r="8" fill="${color}"/>` : ""}
      <circle data-pose-drag="position" cx="${rx}" cy="${ry}" r="18" fill="#32bda2" stroke="#d5fff6" stroke-width="3" style="cursor:grab"/>
      <line x1="${rx}" y1="${ry}" x2="${ax}" y2="${ay}" stroke="#f3cf8e" stroke-width="5"/>
      <circle data-pose-drag="yaw" cx="${ax}" cy="${ay}" r="10" fill="#e4a84c" stroke="#fff0ce" stroke-width="3" style="cursor:crosshair"/>
      <text x="${rx+22}" y="${ry+5}" fill="#dffbf5" font-size="13">Robot</text>
      <text x="${tr.sx(table.length)+8}" y="${tr.sy(-table.width/2)}" fill="#9fb0c2" font-size="12">${fmt(table.length,3)} × ${fmt(table.width,3)} m</text>
    `;
    els.poseLandingSummary.innerHTML = landingDescription(p);
    els.calibrationSideTrajectory.innerHTML = sideTrajectorySvg(p, 760, 330).replace(/^<svg[^>]*>|<\/svg>$/g, "");

    els.poseSvg.querySelectorAll("[data-pose-drag]").forEach(element => element.addEventListener("pointerdown", event => {
      event.preventDefault();
      poseDrag = { mode: element.dataset.poseDrag };
      document.addEventListener("pointermove", onPosePointerMove);
      document.addEventListener("pointerup", onPosePointerUp, { once: true });
    }));
  }

  function renderTableDimensionGraphic() {
    const t = library.calibration.table;
    const width = 760, height = 430;
    const scale = Math.min(175, (width - 190) / t.length, 245 / t.width);
    const x0 = 125;
    const topY = 48;
    const topW = t.length * scale;
    const topH = t.width * scale;
    const sideY = Math.max(355, topY + topH + 65);
    const netH = t.netHeight * scale;
    els.tableDimensionSvg.innerHTML = `
      <text x="30" y="30" fill="#dce4ed" font-size="15" font-weight="700">Top view</text>
      <rect x="${x0}" y="${topY}" width="${topW}" height="${topH}" rx="5" fill="#173e58" stroke="#83a6bd" stroke-width="3"/>
      <line x1="${x0+topW/2}" y1="${topY}" x2="${x0+topW/2}" y2="${topY+topH}" stroke="#d7dee7" stroke-width="4"/>
      <line x1="${x0}" y1="${topY-20}" x2="${x0+topW}" y2="${topY-20}" stroke="#e4a84c" stroke-width="2"/>
      <text x="${x0+topW/2}" y="${topY-26}" text-anchor="middle" fill="#f1cf94" font-size="13">length ${fmt(t.length,3)} m</text>
      <line x1="${x0-22}" y1="${topY}" x2="${x0-22}" y2="${topY+topH}" stroke="#e4a84c" stroke-width="2"/>
      <text x="${x0-30}" y="${topY+topH/2}" text-anchor="middle" transform="rotate(-90 ${x0-30} ${topY+topH/2})" fill="#f1cf94" font-size="13">width ${fmt(t.width,3)} m</text>
      <text x="30" y="${sideY-28}" fill="#dce4ed" font-size="15" font-weight="700">Side profile · table surface and net at the same scale</text>
      <line x1="${x0}" y1="${sideY}" x2="${x0+topW}" y2="${sideY}" stroke="#7890aa" stroke-width="7"/>
      <line x1="${x0+topW/2}" y1="${sideY}" x2="${x0+topW/2}" y2="${sideY-netH}" stroke="#d7dee7" stroke-width="4"/>
      <text x="${x0+topW/2+10}" y="${sideY-netH-8}" fill="#d7dee7" font-size="13">net ${fmt(t.netHeight,4)} m</text>
    `;
  }

  function onPosePointerMove(event) {
    if (!poseDrag) return;
    const rect = els.poseSvg.getBoundingClientRect();
    const vx = (event.clientX - rect.left) / rect.width * 760;
    const vy = (event.clientY - rect.top) / rect.height * 470;
    if (!calibrationViewTransform) return;
    const wx = calibrationViewTransform.wx(vx);
    const wy = calibrationViewTransform.wy(vy);
    const c = library.calibration;

    if (poseDrag.mode === "position") {
      c.pose.x = clamp(wx, -3.5, c.table.length + 1.5, c.pose.x);
      c.pose.y = clamp(wy, -c.table.width, c.table.width, c.pose.y);
    } else {
      c.pose.yawDeg = clamp(degrees(Math.atan2(wy - c.pose.y, wx - c.pose.x)), -180, 180, c.pose.yawDeg);
    }
    saveLibrary();
    renderCalibration();
    renderGraph();
  }

  function onPosePointerUp() {
    document.removeEventListener("pointermove", onPosePointerMove);
    poseDrag = null;
  }

  function guidedState() {
    if (!library.calibration.guided) library.calibration.guided = defaultGuidedCalibration();
    const g = library.calibration.guided;
    if (!Array.isArray(g.shots) || !g.shots.length) rebuildGuidedPlan(false);
    g.currentIndex = Math.min(Math.max(0, Math.round(finite(g.currentIndex, 0))), Math.max(0, g.shots.length - 1));
    return g;
  }

  function guidedCurrentShot() {
    const g = guidedState();
    return g.shots[g.currentIndex] || null;
  }

  function guidedBaseBackXMetres(g = guidedState()) {
    return finite(g.baseBackXcm, 0) / 100;
  }
  function guidedSpeedEstimate(raw) {
    const model = library.calibration.nova.speedModel;
    return LaunchModel.exitSpeedFromRaw(raw, model);
  }
  function guidedPlanSignature(g = guidedState()) {
    const model = LaunchModel.sanitizeLinearModel(library.calibration.nova.speedModel);
    const table = library.calibration.table;
    return JSON.stringify([
      ROBOT_GEOMETRY_REFERENCE,
      g.placement, g.distanceReference, finite(g.baseBackXcm, 0), finite(g.measurementOffsetCm, 0),
      finite(g.elevationMinDeg, 0), finite(g.elevationMaxDeg, 0), finite(g.elevationCount, 0),
      finite(g.speedMinRaw, 0), finite(g.speedMaxRaw, 0), finite(g.speedCount, 0),
      finite(model?.interceptMps, 0), finite(model?.slopeMpsPerRaw, 0),
      finite(model?.calibratedRawMin, 0), finite(model?.calibratedRawMax, 0),
      finite(table?.length, 2.74), finite(table?.netHeight, .1525),
    ]);
  }
  function syncGuidedConfigFromInputs() {
    const g = guidedState();
    g.placement = els.guidedPlacementGround.checked ? "ground" : "table";
    g.distanceReference = g.placement === "ground" ? "base_back" : els.guidedDistanceReference.value;
    g.baseBackXcm = g.placement === "ground" ? 0 : clamp(els.guidedNozzleXInput.value, -300, 300, 0);
    g.measurementOffsetCm = clamp(els.guidedMeasurementOffsetInput.value, -200, 200, 0);
    g.tableHeightCm = clamp(els.guidedTableHeightInput.value, 40, 120, 76);
    g.repeatCount = Math.round(clamp(els.guidedRepeatCountInput.value, 1, 12, 3));
    g.elevationMinDeg = clamp(els.guidedElevationMinInput.value, -20, 60, g.placement === "ground" ? 5 : 10);
    g.elevationMaxDeg = clamp(els.guidedElevationMaxInput.value, -20, 60, g.placement === "ground" ? 45 : 30);
    g.elevationCount = Math.round(clamp(els.guidedElevationCountInput.value, 2, 12, 5));
    g.speedMinRaw = Math.round(clamp(els.guidedSpeedMinInput.value, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, 2000));
    g.speedMaxRaw = Math.round(clamp(els.guidedSpeedMaxInput.value, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, 3000));
    g.speedCount = Math.round(clamp(els.guidedSpeedCountInput.value, 2, 8, g.placement === "ground" ? 6 : 3));
    return g;
  }
  function rebuildGuidedPlan(preserve = true) {
    const g = library.calibration.guided || defaultGuidedCalibration();
    const previous = preserve && Array.isArray(g.shots) ? g.shots : [];
    const previousCurrent = previous[g.currentIndex || 0] || null;
    const previousCurrentKey = previousCurrent ? `${previousCurrent.rawSpeed}|${previousCurrent.elevationDeg}` : null;
    const byKey = new Map(previous.map(shot => [`${shot.rawSpeed}|${shot.elevationDeg}`, shot]));
    const plan = GuidedCalibration.buildPlan({
      placement: g.placement,
      distanceReference: g.distanceReference,
      baseBackXFromNearEdgeM: guidedBaseBackXMetres(g),
      measurementOffsetM: finite(g.measurementOffsetCm, 0) / 100,
      speedModel: library.calibration.nova.speedModel,
      tableLengthM: library.calibration.table.length,
      netXFromNearEdgeM: library.calibration.table.length / 2,
      netHeightM: library.calibration.table.netHeight,
      elevationMinDeg: g.elevationMinDeg,
      elevationMaxDeg: g.elevationMaxDeg,
      elevationCount: g.elevationCount,
      speedMinRaw: g.speedMinRaw,
      speedMaxRaw: g.speedMaxRaw,
      speedCount: g.speedCount,
    });
    g.shots = plan.shots.map(shot => {
      const old = byKey.get(`${shot.rawSpeed}|${shot.elevationDeg}`);
      return old ? { ...shot, distanceCm: old.distanceCm, netClearanceCm: old.netClearanceCm, saved: old.saved } : shot;
    });
    const preservedIndex = previousCurrentKey ? g.shots.findIndex(shot => `${shot.rawSpeed}|${shot.elevationDeg}` === previousCurrentKey) : -1;
    g.currentIndex = preservedIndex >= 0 ? preservedIndex : Math.min(g.currentIndex || 0, Math.max(0, g.shots.length - 1));
    g.planSignature = guidedPlanSignature(g);
    g.lastResult = null;
    library.calibration.guided = g;
    saveLibrary();
  }
  function setGuidedPlacement(placement) {
    const g = guidedState();
    if (placement === g.placement) return;
    g.placement = placement;
    if (placement === "ground") {
      g.distanceReference = "base_back";
      g.baseBackXcm = 0;
      g.elevationMinDeg = 5;
      g.elevationMaxDeg = 45;
      g.elevationCount = 5;
      g.speedMinRaw = 2000;
      g.speedMaxRaw = 3000;
      g.speedCount = 6;
      for (const shot of g.shots || []) shot.netClearanceCm = null;
    } else {
      g.distanceReference = "net";
      g.baseBackXcm = 0;
      g.elevationMinDeg = 10;
      g.elevationMaxDeg = 30;
      g.elevationCount = 5;
      g.speedMinRaw = 2000;
      g.speedMaxRaw = 3000;
      g.speedCount = 3;
    }
    g.currentIndex = 0;
    rebuildGuidedPlan(false);
    renderGuidedCalibration();
  }
  function renderGuidedCalibration() {
    const g = guidedState();
    if (g.planSignature !== guidedPlanSignature(g)) rebuildGuidedPlan(true);
    const ground = g.placement === "ground";
    els.guidedPlacementTable.checked = !ground;
    els.guidedPlacementGround.checked = ground;
    if (ground) { g.distanceReference = "base_back"; g.baseBackXcm = 0; }
    els.guidedDistanceReference.value = g.distanceReference;
    els.guidedDistanceReference.disabled = ground;
    els.guidedNozzleXInput.value = g.baseBackXcm;
    els.guidedNozzleXInput.disabled = ground;
    els.guidedMeasurementOffsetInput.value = g.measurementOffsetCm ?? 0;
    els.guidedTableHeightInput.value = g.tableHeightCm;
    els.guidedRepeatCountInput.value = g.repeatCount;
    els.guidedElevationMinInput.value = g.elevationMinDeg;
    els.guidedElevationMaxInput.value = g.elevationMaxDeg;
    els.guidedElevationCountInput.value = g.elevationCount;
    els.guidedSpeedMinInput.value = g.speedMinRaw;
    els.guidedSpeedMaxInput.value = g.speedMaxRaw;
    els.guidedSpeedCountInput.value = g.speedCount;
    els.guidedTableHeightField.hidden = true;
    els.calibrationGuidedPanel.classList.toggle("ground-mode", ground);
    els.guidedNozzleXLabel.textContent = "Base back from near edge";
    els.guidedNozzleXHint.textContent = ground ? "Ground calibration defines the back of the base as x = 0." : "Position of the back of the base relative to the near table edge.";
    els.guidedPlacementHelp.innerHTML = ground
      ? `<strong>Ground setup:</strong> place the robot on a flat floor and measure from the <strong>back of the base</strong> to first ground contact. Geometry is fixed; only the two coefficients of the speed line are fitted.`
      : `<strong>Table setup:</strong> x refers to the <strong>back of the base</strong>. The fixed yaw/pitch pivot chain determines the moving release point.`;
    const refText = g.distanceReference === "base_back" ? "0 cm at the back of the robot base; positive is forward along the shot."
      : g.distanceReference === "net" ? "0 cm at the net; positive is toward the opponent."
      : g.distanceReference === "near_edge" ? "0 cm at the near table edge; positive is toward the net."
      : "0 cm directly below the moving wheel/release point; positive is forward.";
    els.guidedReferenceHint.textContent = refText;
    els.guidedDistanceLabel.textContent = ground ? "Distance from back of base" : "Landing distance";
    els.guidedNetHeightInput.disabled = ground;
    if (ground) els.guidedNetHeightInput.value = "";
    els.guidedComputeHelp.textContent = "One global line v = intercept + slope × raw is fitted directly to all included shots. Per-shot distance σ scales as predicted distance / sin(predicted incidence), then iterative 3.5-MAD rejects inconsistent standardized residuals.";
    els.guidedSpeedMinHint.textContent = `≈ ${fmt(guidedSpeedEstimate(g.speedMinRaw),2)} m/s from current linear calibration`;
    els.guidedSpeedMaxHint.textContent = `≈ ${fmt(guidedSpeedEstimate(g.speedMaxRaw),2)} m/s from current linear calibration`;
    els.guidedShotCountBadge.textContent = `${g.shots.length} shots · sorted by predicted distance`;
    const shot = guidedCurrentShot();
    if (shot) {
      els.guidedProgressText.textContent = `${g.currentIndex + 1} / ${g.shots.length}`;
      els.guidedCurrentElevation.textContent = `${fmt(shot.elevationDeg,1)}°`;
      els.guidedCurrentSpeed.textContent = `${Math.round(shot.rawSpeed)}`;
      const predicted = Number.isFinite(shot.predictedDistanceM) ? ` · predicted ${fmt(shot.predictedDistanceM * 100,0)} cm` : "";
      els.guidedCurrentSpeedMps.textContent = `≈ ${fmt(guidedSpeedEstimate(shot.rawSpeed),2)} m/s${predicted}`;
      els.guidedDistanceInput.value = shot.distanceCm ?? "";
      els.guidedNetHeightInput.value = ground ? "" : (shot.netClearanceCm ?? "");
    }
    els.guidedPreviousBtn.disabled = g.currentIndex <= 0;
    els.guidedNextBtn.disabled = g.currentIndex >= g.shots.length - 1;
    els.guidedFeedBtn.textContent = calibrationFeedRunning ? "Stop shooting" : "Start shooting";
    els.guidedFeedBtn.classList.toggle("running", calibrationFeedRunning);
    const snap = robot?.snapshot?.();
    if (calibrationFeedRunning) els.guidedFeedStatus.textContent = `Feeding ${g.repeatCount} repeated balls at 0.5 Hz for the current setting. Stop at any time.`;
    else if (!snap?.browserSupported && !snap?.connected) els.guidedFeedStatus.textContent = "Live shooting needs Web Bluetooth in a compatible Chromium browser. Data entry and fitting still work offline.";
    else if (!snap?.connected) els.guidedFeedStatus.textContent = "Press Start shooting to connect Nova and begin a low-pace repeated feed.";
    else els.guidedFeedStatus.textContent = "Nova connected. Start shooting uses equal wheel inputs and 0.5 Hz feed.";
    renderGuidedMeasurementTable();
    renderGuidedResult();
  }
  function renderGuidedMeasurementTable() {
    const g = guidedState();
    const distanceCount = g.shots.filter(s => s.distanceCm != null).length;
    const heightCount = g.shots.filter(s => s.netClearanceCm != null).length;
    const visited = g.shots.filter(s => s.saved).length;
    const ground = g.placement === "ground";
    els.guidedMeasurementSummary.innerHTML = ground
      ? `<span>${visited}/${g.shots.length} visited</span><span>${distanceCount} ground distances</span>`
      : `<span>${visited}/${g.shots.length} visited</span><span>${distanceCount} distances</span><span>${heightCount} net heights</span>`;
    els.guidedMeasurementBody.innerHTML = g.shots.map((shot, index) => {
      const active = index === g.currentIndex ? " active" : "";
      const status = shot.saved ? (shot.distanceCm == null && shot.netClearanceCm == null ? "skipped" : "saved") : "pending";
      return `<tr class="${active}" data-guided-row="${index}"><td>${index + 1}</td><td>${fmt(shot.elevationDeg,1)}°</td><td>${Math.round(shot.rawSpeed)}</td><td>${shot.distanceCm == null ? "—" : `${fmt(shot.distanceCm,1)} cm`}</td><td class="net-height-column">${shot.netClearanceCm == null ? "—" : `${fmt(shot.netClearanceCm,1)} cm`}</td><td><span class="measurement-state ${status}">${status}</span></td></tr>`;
    }).join("");
  }

  function saveGuidedCurrentInputs() {
    const shot = guidedCurrentShot();
    if (!shot) return;
    const distanceRaw = String(els.guidedDistanceInput.value).trim();
    const heightRaw = String(els.guidedNetHeightInput.value).trim();
    shot.distanceCm = distanceRaw === "" ? null : finite(distanceRaw, null);
    shot.netClearanceCm = guidedState().placement === "ground" ? null : (heightRaw === "" ? null : finite(heightRaw, null));
    shot.saved = true;
    guidedState().lastResult = null;
    saveLibrary();
  }

  function moveGuidedCurrent(delta) {
    const g = guidedState();
    g.currentIndex = Math.max(0, Math.min(g.shots.length - 1, g.currentIndex + delta));
    saveLibrary();
    renderGuidedCalibration();
  }

  async function saveGuidedAndNext() {
    const restartFeed = calibrationFeedRunning;
    if (restartFeed) await stopGuidedFeed();
    saveGuidedCurrentInputs();
    const g = guidedState();
    if (g.currentIndex < g.shots.length - 1) g.currentIndex += 1;
    saveLibrary();
    renderGuidedCalibration();
    if (restartFeed) await startGuidedFeed();
  }

  function guidedDirectPacket() {
    if (!Protocol) throw new Error("Robot protocol module is unavailable.");
    const g = guidedState();
    const shot = guidedCurrentShot();
    if (!shot) throw new Error("No calibration shot is selected.");
    const record = Protocol.packBallRecord({
      wheelA: Math.round(shot.rawSpeed),
      wheelB: Math.round(shot.rawSpeed),
      pitchDeg: shot.elevationDeg,
      yawDeg: 0,
      frequencyHz: 0.5,
      count: g.repeatCount,
    });
    return {
      packet: Protocol.buildStartPacket([record], { mode: 1, value: 1, sequence: 0 }),
      expectedDurationMs: g.repeatCount * 2000,
      shot,
    };
  }

  async function startGuidedFeed() {
    if (calibrationFeedRunning) return;
    if (playbackRunning || calibrationTestRunning || robotIsActive()) {
      toast("Stop the current robot activity before starting calibration feed.");
      return;
    }
    if (!robot) {
      toast("Robot controller module is unavailable.");
      return;
    }
    calibrationFeedRunning = true;
    armRobotIdleStop();
    noteRobotUse();
    calibrationFeedToken += 1;
    const token = calibrationFeedToken;
    renderGuidedCalibration();
    try {
      if (!robot.connected || !robot.authenticated) {
        calibrationFeedRunning = false;
        requestRobotConnection("Guided calibration shooting", () => startGuidedFeed());
        return;
      }
      while (calibrationFeedRunning && token === calibrationFeedToken) {
        await robot.ensureReadyForStart();
        if (!calibrationFeedRunning || token !== calibrationFeedToken) break;
        const direct = guidedDirectPacket();
        await robot.startBatch(direct.packet, {
          timeoutMs: Math.max(20000, direct.expectedDurationMs + 12000),
          expectedDurationMs: direct.expectedDurationMs,
          description: `guided calibration raw ${direct.shot.rawSpeed}, ${fmt(direct.shot.elevationDeg,1)} deg, repeated ${guidedState().repeatCount}`,
        });
      }
    } catch (error) {
      if (calibrationFeedRunning && token === calibrationFeedToken) toast(`Calibration feed stopped: ${error instanceof Error ? error.message : error}`);
    } finally {
      if (token === calibrationFeedToken) calibrationFeedRunning = false;
      updateRobotUI();
      renderGuidedCalibration();
      if (robot?.connected) noteRobotUse();
    }
  }

  async function stopGuidedFeed() {
    if (!calibrationFeedRunning) return;
    calibrationFeedRunning = false;
    calibrationFeedToken += 1;
    renderGuidedCalibration();
    if (robot?.connected && robotIsActive()) {
      try { await robot.stopAndWaitFree(); } catch (error) { toast(`Stop not confirmed: ${error.message}`); }
    }
    updateRobotUI();
    renderGuidedCalibration();
    if (robot?.connected) noteRobotUse();
  }

  async function toggleGuidedFeed() {
    if (calibrationFeedRunning) await stopGuidedFeed();
    else await startGuidedFeed();
  }

  function guidedFitSetup() {
    const g = guidedState();
    return {
      placement: g.placement,
      distanceReference: g.distanceReference,
      baseBackXFromNearEdgeM: guidedBaseBackXMetres(g),
      tableLengthM: library.calibration.table.length,
      netXFromNearEdgeM: library.calibration.table.length / 2,
      netHeightM: library.calibration.table.netHeight,
      measurementOffsetM: finite(g.measurementOffsetCm, 0) / 100,
      distanceNoisePerM: 0.015,
      madThreshold: 3.5,
      maxMadIterations: 8,
      netClearanceSigmaM: 0.01,
      speedModel: library.calibration.nova.speedModel,
      dt: 0.004,
    };
  }
  function computeGuidedCalibration() {
    syncGuidedConfigFromInputs();
    saveGuidedCurrentInputs();
    els.guidedComputeBtn.disabled = true;
    els.guidedComputeStatus.textContent = "Computing weighted robust two-parameter fit…";
    els.guidedFitBadge.textContent = "Computing";
    const g = guidedState();
    try {
      g.lastResult = GuidedCalibration.calibrate(g.shots, guidedFitSetup());
      saveLibrary();
      els.guidedComputeStatus.textContent = `Calibration computed: ${g.lastResult.distanceCount} used, ${g.lastResult.distanceRejectedCount} MAD-rejected. Review before applying.`;
      renderGuidedResult();
    } catch (error) {
      g.lastResult = null;
      els.guidedFitBadge.textContent = "Needs data";
      els.guidedFitBadge.className = "status-badge invalid";
      els.guidedComputeStatus.textContent = error instanceof Error ? error.message : String(error);
    } finally { els.guidedComputeBtn.disabled = false; }
  }
  function residualGroupMeans(rows, key) {
    const groups = new Map();
    for (const row of rows || []) {
      if (!Number.isFinite(row?.distanceErrorM) || !Number.isFinite(Number(row?.[key]))) continue;
      const value = Number(row[key]);
      if (!groups.has(value)) groups.set(value, []);
      groups.get(value).push(row.distanceErrorM * 100);
    }
    return [...groups.entries()].sort((a,b) => a[0] - b[0]).map(([value, errors]) => ({
      value,
      meanCm: errors.reduce((sum, error) => sum + error, 0) / errors.length,
      count: errors.length,
    }));
  }

  function guidedResidualChartSvg(rows, key, title, xLabel) {
    const valid = (rows || []).filter(row => Number.isFinite(row?.distanceErrorM) && Number.isFinite(Number(row?.[key])));
    if (!valid.length) return `<div class="residual-chart-empty">No distance residuals available.</div>`;
    const width = 620, height = 250;
    const pad = { left: 52, right: 18, top: 34, bottom: 42 };
    const xs = valid.map(row => Number(row[key]));
    const xMin = Math.min(...xs), xMax = Math.max(...xs);
    const errorsCm = valid.map(row => row.distanceErrorM * 100);
    const rawMax = Math.max(1, ...errorsCm.map(Math.abs));
    const yMax = Math.max(2, Math.ceil(rawMax / 2) * 2);
    const sx = value => pad.left + (xMax === xMin ? 0.5 : (value - xMin) / (xMax - xMin)) * (width - pad.left - pad.right);
    const sy = value => pad.top + (yMax - value) / (2 * yMax) * (height - pad.top - pad.bottom);
    const zeroY = sy(0);
    const groups = residualGroupMeans(valid, key);
    const meansPath = groups.map((group, index) => `${index ? "L" : "M"}${sx(group.value).toFixed(1)},${sy(group.meanCm).toFixed(1)}`).join(" ");
    const uniqueX = [...new Set(xs)].sort((a,b) => a-b);
    const xTicks = uniqueX.length <= 8 ? uniqueX : [xMin, xMax];
    const pointMarkup = valid.map(row => {
      const errorCm = row.distanceErrorM * 100;
      const measured = Number.isFinite(row.distanceM) ? `${fmt(row.distanceM * 100,1)} cm measured` : "measurement unavailable";
      const predicted = Number.isFinite(row.predictedDistanceM) ? `${fmt(row.predictedDistanceM * 100,1)} cm predicted` : "prediction unavailable";
      return `<circle cx="${sx(Number(row[key])).toFixed(1)}" cy="${sy(errorCm).toFixed(1)}" r="4.2" class="residual-point"><title>Raw ${Math.round(row.rawSpeed)} · ${fmt(row.elevationDeg,1)}° · ${measured} · ${predicted} · error ${errorCm >= 0 ? "+" : ""}${fmt(errorCm,2)} cm</title></circle>`;
    }).join("");
    const meansMarkup = groups.map(group => `<circle cx="${sx(group.value).toFixed(1)}" cy="${sy(group.meanCm).toFixed(1)}" r="5.2" class="residual-mean"><title>Group mean ${group.meanCm >= 0 ? "+" : ""}${fmt(group.meanCm,2)} cm · ${group.count} shots</title></circle>`).join("");
    return `<figure class="residual-chart-card">
      <figcaption><strong>${escapeHtml(title)}</strong><small>Predicted − measured landing distance</small></figcaption>
      <svg class="residual-chart" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escapeHtml(title)}">
        <line x1="${pad.left}" y1="${zeroY.toFixed(1)}" x2="${width-pad.right}" y2="${zeroY.toFixed(1)}" class="residual-zero"/>
        <line x1="${pad.left}" y1="${pad.top}" x2="${pad.left}" y2="${height-pad.bottom}" class="residual-axis"/>
        <line x1="${pad.left}" y1="${height-pad.bottom}" x2="${width-pad.right}" y2="${height-pad.bottom}" class="residual-axis"/>
        <text x="${pad.left-8}" y="${sy(yMax)+4}" text-anchor="end" class="residual-tick">+${fmt(yMax,0)}</text>
        <text x="${pad.left-8}" y="${zeroY+4}" text-anchor="end" class="residual-tick">0</text>
        <text x="${pad.left-8}" y="${sy(-yMax)+4}" text-anchor="end" class="residual-tick">−${fmt(yMax,0)}</text>
        <text x="15" y="${height/2}" transform="rotate(-90 15 ${height/2})" text-anchor="middle" class="residual-axis-label">error (cm)</text>
        ${xTicks.map(value => `<g><line x1="${sx(value)}" y1="${height-pad.bottom}" x2="${sx(value)}" y2="${height-pad.bottom+5}" class="residual-axis"/><text x="${sx(value)}" y="${height-pad.bottom+19}" text-anchor="middle" class="residual-tick">${key === "rawSpeed" ? Math.round(value) : `${fmt(value,0)}°`}</text></g>`).join("")}
        <text x="${(pad.left+width-pad.right)/2}" y="${height-5}" text-anchor="middle" class="residual-axis-label">${escapeHtml(xLabel)}</text>
        ${meansPath ? `<path d="${meansPath}" class="residual-mean-line"/>` : ""}
        ${pointMarkup}${meansMarkup}
      </svg>
      <div class="residual-legend"><span><i class="residual-point-key"></i>shot</span><span><i class="residual-mean-key"></i>group mean</span></div>
    </figure>`;
  }

  function guidedResidualDiagnosticsMarkup(result) {
    const rows = (result.residualRows || []).filter(row => Number.isFinite(row?.distanceErrorM));
    if (!rows.length) return "";
    const included = rows.filter(row => row.included !== false);
    const rejected = rows.filter(row => row.included === false);
    const diagnostics = result.distanceDiagnostics || GuidedCalibration.summarizeDistanceResiduals(included);
    const biasCm = diagnostics?.meanErrorM == null ? null : diagnostics.meanErrorM * 100;
    const elevTrendCmPer10 = diagnostics?.elevationTrendMPerDeg == null ? null : diagnostics.elevationTrendMPerDeg * 1000;
    const speedTrendCmPer100 = diagnostics?.speedTrendMPerRaw == null ? null : diagnostics.speedTrendMPerRaw * 10000;
    const rejectedMarkup = rejected.length ? `<ul>${rejected.map(row => `<li>raw ${Math.round(row.rawSpeed)}, ${fmt(row.elevationDeg,1)}°: error ${fmt(row.distanceErrorM * 100,2)} cm · σ ${fmt(row.measurementSigmaM * 100,2)} cm · z ${fmt(row.standardizedResidual,2)}</li>`).join("")}</ul>` : "<p>No distance measurements were rejected.</p>";
    return `<section class="fit-diagnostics">
      <div class="fit-diagnostics-heading"><div><h4>Robust fit diagnostics</h4><p>Residuals are standardized by the distance/incidence uncertainty before iterative MAD rejection. The motor model always remains one line.</p></div><button id="guidedDownloadResidualsBtn" class="button ghost" type="button">Download residuals CSV</button></div>
      <div class="fit-diagnostic-stats">
        <div><span>Used / rejected</span><strong>${result.distanceCount} / ${result.distanceRejectedCount || 0}</strong></div>
        <div><span>Mean bias</span><strong>${biasCm == null ? "—" : `${biasCm >= 0 ? "+" : ""}${fmt(biasCm,2)} cm`}</strong></div>
        <div><span>Elevation trend</span><strong>${elevTrendCmPer10 == null ? "—" : `${elevTrendCmPer10 >= 0 ? "+" : ""}${fmt(elevTrendCmPer10,2)} cm / 10°`}</strong></div>
        <div><span>Speed trend</span><strong>${speedTrendCmPer100 == null ? "—" : `${speedTrendCmPer100 >= 0 ? "+" : ""}${fmt(speedTrendCmPer100,2)} cm / 100 raw`}</strong></div>
      </div>
      <div class="residual-chart-grid">${guidedResidualChartSvg(rows, "elevationDeg", "Residual by elevation", "elevation")}${guidedResidualChartSvg(rows, "rawSpeed", "Residual by wheel input", "raw wheel input")}</div>
      <div class="pitch-geometry-note"><strong>Fixed geometry</strong><p>Base→yaw 24.2 cm; yaw→pitch 7.5 cm; pitch→wheels 7.5 cm; yaw pivot height 24.0 cm. None are fitted.</p>${rejectedMarkup}</div>
    </section>`;
  }
  function exportGuidedMeasurements() {
    const g = guidedState();
    const header = ["index","raw_speed","elevation_deg","entered_distance_cm","measurement_offset_cm","corrected_distance_cm","net_clearance_cm","visited"];
    const offset = finite(g.measurementOffsetCm, 0);
    const rows = (g.shots || []).map((shot, index) => [
      index + 1,
      shot.rawSpeed,
      shot.elevationDeg,
      shot.distanceCm ?? "",
      offset,
      shot.distanceCm == null ? "" : finite(shot.distanceCm, 0) + offset,
      shot.netClearanceCm ?? "",
      Boolean(shot.saved),
    ].join(","));
    downloadTextFile(`nova-calibration-measurements-${new Date().toISOString().slice(0,10)}.csv`, [header.join(","), ...rows].join("\n"), "text/csv");
    toast("Calibration measurements exported");
  }

  function downloadGuidedResiduals() {
    const result = guidedState().lastResult;
    const rows = (result?.residualRows || []).filter(row => Number.isFinite(row?.distanceErrorM));
    if (!rows.length) { toast("No residual data to download"); return; }
    const header = ["raw_speed","elevation_deg","entered_distance_cm","corrected_distance_cm","predicted_distance_cm","error_cm","measurement_sigma_cm","incidence_deg","standardized_residual","included","rejection_iteration","measurement_offset_cm","measured_net_clearance_cm","predicted_net_clearance_cm","clearance_error_cm"];
    const body = rows.map(row => [
      row.rawSpeed, row.elevationDeg,
      row.enteredDistanceM == null ? "" : row.enteredDistanceM * 100,
      row.distanceM == null ? "" : row.distanceM * 100,
      row.predictedDistanceM == null ? "" : row.predictedDistanceM * 100,
      row.distanceErrorM == null ? "" : row.distanceErrorM * 100,
      row.measurementSigmaM == null ? "" : row.measurementSigmaM * 100,
      row.incidenceDeg == null ? "" : row.incidenceDeg,
      row.standardizedResidual == null ? "" : row.standardizedResidual,
      row.included == null ? "" : row.included,
      row.rejectionIteration ?? "",
      (result.measurementOffsetM || 0) * 100,
      row.netClearanceM == null ? "" : row.netClearanceM * 100,
      row.predictedClearanceM == null ? "" : row.predictedClearanceM * 100,
      row.clearanceErrorM == null ? "" : row.clearanceErrorM * 100,
    ].map(value => typeof value === "number" ? Number(value.toFixed(6)) : value).join(","));
    downloadTextFile("nova-calibration-residuals.csv", [header.join(","), ...body].join("\n"), "text/csv");
    toast("Calibration residuals downloaded");
  }
  function renderGuidedResult() {
    const g = guidedState();
    const result = g.lastResult;
    if (!result) {
      els.guidedResults.hidden = true;
      if (!els.guidedComputeStatus.textContent) els.guidedFitBadge.textContent = "Not computed";
      if (!els.guidedComputeStatus.textContent) els.guidedFitBadge.className = "status-badge neutral";
      return;
    }
    const good = result.distanceRmseM != null && result.distanceRmseM <= 0.05;
    els.guidedFitBadge.textContent = good ? "Good fit" : "Review fit";
    els.guidedFitBadge.className = `status-badge ${good ? "valid" : "neutral"}`;
    const sampleRaws = [result.speedModel.calibratedRawMin, 2200, 2400, 2600, 2800, result.speedModel.calibratedRawMax]
      .filter((raw, index, values) => Number.isFinite(raw) && values.indexOf(raw) === index)
      .sort((a, b) => a - b);
    const samples = sampleRaws.map(raw => ({ raw, speedMps: LaunchModel.exitSpeedFromRaw(raw, result.speedModel) }));
    const clearanceLine = result.placement === "ground" ? "Not used in flat-ground mode" : (result.clearanceRmseM == null ? "No net-height measurements used" : `Net-height RMSE ${fmt(result.clearanceRmseM * 100,2)} cm (${result.clearanceCount} values)`);
    els.guidedResults.innerHTML = `
      <div class="fit-summary-grid">
        <div><span>Mechanical geometry</span><strong>Fixed</strong><small>24.2 → 7.5 → 7.5 cm · pivot height 24.0 cm</small></div>
        <div><span>Speed model</span><strong>2 parameters</strong><small>intercept + slope × raw; no knots</small></div>
        <div><span>Landing RMSE</span><strong>${result.distanceRmseM == null ? "—" : `${fmt(result.distanceRmseM * 100,2)} cm`}</strong><small>${result.distanceCount} used · ${result.distanceRejectedCount || 0} rejected</small></div>
        <div><span>Vertical check</span><strong>${result.clearanceRmseM == null ? "—" : `${fmt(result.clearanceRmseM * 100,2)} cm`}</strong><small>${clearanceLine}</small></div>
      </div>
      <div class="speed-map-result">
        <h4>Global linear raw wheel input → launch speed</h4>
        <p class="fit-equation">v = ${fmt(result.speedModel.interceptMps,6)} + ${fmt(result.speedModel.slopeMpsPerRaw,9)} × raw <span>m/s · calibrated raw ${Math.round(result.speedModel.calibratedRawMin)}–${Math.round(result.speedModel.calibratedRawMax)}</span></p>
        ${samples.map(p => `<div><span>${Math.round(p.raw)}</span><strong>${fmt(p.speedMps,3)} m/s</strong><small>derived from the same line</small></div>`).join("")}
      </div>
      ${guidedResidualDiagnosticsMarkup(result)}
      <button id="guidedApplyResultBtn" class="button primary wide" type="button">Apply speed calibration to Robot Studio</button>`;
    els.guidedResults.hidden = false;
    $("guidedApplyResultBtn")?.addEventListener("click", applyGuidedCalibrationResult);
    $("guidedDownloadResidualsBtn")?.addEventListener("click", downloadGuidedResiduals);
  }
  function applyGuidedCalibrationResult() {
    const result = guidedState().lastResult;
    if (!result) return;
    library.calibration.geometryReference = ROBOT_GEOMETRY_REFERENCE;
    library.calibration.nova.speedModel = LaunchModel.sanitizeLinearModel(result.speedModel);
    saveLibrary();
    renderAll();
    renderCalibration();
    toast("Linear Nova speed calibration applied; fixed geometry and robot pose were left unchanged");
  }
  function bindGuidedCalibrationInputs() {
    els.calibrationGuidedTab.addEventListener("click", () => setCalibrationTab("guided"));
    els.guidedPlacementTable.addEventListener("change", () => { if (els.guidedPlacementTable.checked) setGuidedPlacement("table"); });
    els.guidedPlacementGround.addEventListener("change", () => { if (els.guidedPlacementGround.checked) setGuidedPlacement("ground"); });
    els.guidedDistanceReference.addEventListener("change", () => { if (guidedState().placement !== "ground") guidedState().distanceReference = els.guidedDistanceReference.value; saveLibrary(); renderGuidedCalibration(); });
    els.guidedMeasurementOffsetInput.addEventListener("change", () => { const g = guidedState(); g.measurementOffsetCm = clamp(els.guidedMeasurementOffsetInput.value, -200, 200, 0); g.planSignature = ""; g.lastResult = null; saveLibrary(); renderGuidedCalibration(); });
    els.guidedBuildPlanBtn.addEventListener("click", () => {
      try { syncGuidedConfigFromInputs(); rebuildGuidedPlan(true); renderGuidedCalibration(); toast("Calibration test plan updated"); }
      catch (error) { toast(error instanceof Error ? error.message : String(error)); }
    });
    els.guidedResetPlanBtn.addEventListener("click", () => { library.calibration.guided = defaultGuidedCalibration(); saveLibrary(); renderGuidedCalibration(); toast("Calibration plan reset to recommended defaults"); });
    els.guidedSaveNextBtn.addEventListener("click", () => { void saveGuidedAndNext(); });
    els.guidedPreviousBtn.addEventListener("click", () => moveGuidedCurrent(-1));
    els.guidedNextBtn.addEventListener("click", () => moveGuidedCurrent(1));
    els.guidedFeedBtn.addEventListener("click", () => { void toggleGuidedFeed(); });
    els.guidedComputeBtn.addEventListener("click", computeGuidedCalibration);
    els.guidedExportMeasurementsBtn?.addEventListener("click", exportGuidedMeasurements);
    els.guidedMeasurementBody.addEventListener("click", event => {
      const row = event.target.closest("tr[data-guided-row]");
      if (!row) return;
      guidedState().currentIndex = clamp(row.dataset.guidedRow, 0, guidedState().shots.length - 1, 0);
      saveLibrary();
      renderGuidedCalibration();
    });
  }

  function bindCalibrationInputs() {
    const bindings = [
      [els.rotationTypeInput, value => library.calibration.rotationType = Math.round(clamp(value, 0, 7, 0))],
      [els.gravityInput, value => library.calibration.gravity = clamp(value, 1, 20, 9.80665)],
      [els.ballDiameterInput, value => library.calibration.physics.ballDiameterM = clamp(value, .01, .1, .04)],
      [els.ballMassInput, value => library.calibration.physics.ballMassKg = clamp(Number(value) / 1000, .0005, .02, .0027)],
      [els.airTemperatureInput, value => library.calibration.physics.airTemperatureC = clamp(value, -30, 60, 20)],
      [els.airPressureInput, value => library.calibration.physics.airPressureKpa = clamp(value, 70, 110, 101.325)],
      [els.windXInput, value => library.calibration.physics.wind.x = clamp(value, -10, 10, 0)],
      [els.windYInput, value => library.calibration.physics.wind.y = clamp(value, -10, 10, 0)],
      [els.windZInput, value => library.calibration.physics.wind.z = clamp(value, -10, 10, 0)],
      [els.dragScaleInput, value => library.calibration.physics.dragScale = clamp(value, .1, 3, 1)],
      [els.magnusScaleInput, value => library.calibration.physics.magnusScale = clamp(value, .1, 3, 1)],
      [els.airGasConstantInput, value => library.calibration.physics.dryAirGasConstant = clamp(value, 250, 330, 287.05)],
      [els.sutherlandMu0Input, value => library.calibration.physics.sutherlandMu0 = clamp(value, 1e-6, 1e-4, 1.716e-5)],
      [els.sutherlandT0Input, value => library.calibration.physics.sutherlandT0 = clamp(value, 150, 500, 273.15)],
      [els.sutherlandSInput, value => library.calibration.physics.sutherlandS = clamp(value, 1, 500, 110.4)],
      [els.timeStepInput, value => library.calibration.timeStep = clamp(value, .001, .02, .004)],
      [els.maxFlightInput, value => library.calibration.maxFlightTime = clamp(value, .5, 10, 4)],
      [els.rawAtZeroSpeedInput, value => library.calibration.nova.rawAtZeroSpeedLevel = clamp(value, 0, 20000, 969.9321047526674)],
      [els.rawPerSpeedInput, value => library.calibration.nova.rawPerSpeedLevel = clamp(value, .0001, 5000, 630.455868089234)],
      [els.rawDeltaPerSpinInput, value => library.calibration.nova.rawDeltaPerSpinLevel = clamp(value, .0001, 5000, 342.036255843120)],
      [els.upDownAtZeroInput, value => library.calibration.nova.upDownAtZeroDeg = clamp(value, -100, 200, 10)],
      [els.upDownPerDegreeInput, value => library.calibration.nova.upDownPerDegree = clamp(value, .01, 30, 3)],
      [els.yawPerPlacementInput, value => library.calibration.nova.yawDegreesPerPlacement = clamp(value, .01, 30, 2.2)],
      [els.testSpeedInput, value => library.calibration.testShot.speedMps = clamp(value, 1, 20, 8)],
      [els.testSpinInput, value => library.calibration.testShot.spinRps = clamp(value, -120, 120, 0)],
      [els.testElevationInput, value => library.calibration.testShot.elevationDeg = clamp(value, -20, 45, 4)],
      [els.testAimInput, value => library.calibration.testShot.aimDeg = clamp(value, -60, 60, 0)],
      [els.tableLengthInput, value => library.calibration.table.length = clamp(value, .5, 10, 2.74)],
      [els.tableWidthInput, value => library.calibration.table.width = clamp(value, .3, 5, 1.525)],
      [els.netHeightInput, value => library.calibration.table.netHeight = clamp(value, .01, 1, .1525)],
    ];
    for (const [element, setter] of bindings) element.addEventListener("change", () => {
      setter(element.value);
      saveLibrary();
      renderCalibration();
      renderRunPage();
      renderGraph();
      renderInspector();
    });
    bindGuidedCalibrationInputs();
    els.calibrationPoseTab.addEventListener("click", () => setCalibrationTab("pose"));
    els.calibrationTableTab.addEventListener("click", () => setCalibrationTab("table"));
    els.novaScaleTableBody.addEventListener("change", event => {
      const input = event.target.closest("[data-nova-index][data-nova-field]");
      if (!input) return;
      const index = Number(input.dataset.novaIndex);
      const field = input.dataset.novaField;
      const point = library.calibration.nova.spinsightCurve[index];
      if (!point) return;
      if (field === "maxSpinSetting") point.maxSpinSetting = clamp(input.value, 0, 10, point.maxSpinSetting);
      if (field === "maxSpinRps") point.maxSpinRps = clamp(input.value, 0, 200, point.maxSpinRps);
      saveLibrary();
      renderCalibration();
      renderGraph();
      renderInspector();
    });
    els.resetPhysicsBtn.addEventListener("click", () => {
      library.calibration.physics = defaultPhysicsCalibration();
      library.calibration.gravity = 9.80665;
      library.calibration.timeStep = .004;
      library.calibration.maxFlightTime = 4;
      saveLibrary();
      renderCalibration();
      renderGraph();
      renderInspector();
      toast("Published flight-model defaults restored");
    });
    els.resetSpinsightBtn.addEventListener("click", () => {
      library.calibration.nova.spinsightCurve = spinsightReferenceCurve();
      saveLibrary();
      renderCalibration();
      renderGraph();
      renderInspector();
      toast("Spin-capacity defaults restored; the linear speed calibration was preserved");
    });
    els.resetRegulationBtn.addEventListener("click", () => {
      library.calibration.table = regulationTable();
      saveLibrary();
      renderCalibration();
      renderGraph();
      renderInspector();
      toast("Regulation table dimensions restored");
    });
    els.simulateTestShotBtn.addEventListener("click", () => {
      void runCalibrationTestShot();
    });
  }

  function robotIsActive() {
    return Boolean(robot?.connected && [4, 5, 6, 7, 60].includes(robot.wireState));
  }

  function liveTrajectoryTuningIsActive() {
    return DrillAdjustments.hasActiveTuning({ ...liveTuning, pacePct: 0 });
  }

  function formatTuningPercent(value) {
    const n = Math.round(finite(value, 0));
    return `${n > 0 ? "+" : ""}${n}%`;
  }

  function tunedDelaySeconds(seconds) {
    return DrillAdjustments.delayWithPace(seconds, liveTuning);
  }

  function tuningElevationBounds() {
    const nova = library.calibration.nova;
    const slope = finite(nova.upDownPerDegree, 0);
    let minElevationDeg = -20;
    let maxElevationDeg = 45;
    if (Math.abs(slope) > 1e-9) {
      const a = (-50 - finite(nova.upDownAtZeroDeg, 10)) / slope;
      const b = (100 - finite(nova.upDownAtZeroDeg, 10)) / slope;
      minElevationDeg = Math.max(minElevationDeg, Math.min(a, b));
      maxElevationDeg = Math.min(maxElevationDeg, Math.max(a, b));
    }
    return { minElevationDeg, maxElevationDeg };
  }

  function liveTuningOptions() {
    const range = LaunchModel.hardwareSpeedRange(library.calibration.nova.speedModel);
    return {
      ...tuningElevationBounds(),
      minSpeedMps: range.minMps,
      maxSpeedMps: range.maxMps,
      landingToleranceM: .04,
      clearanceToleranceM: .01,
      minNetClearanceM: .002,
    };
  }
  function calibrationAtPose(pose) {
    return { ...library.calibration, pose: { ...pose } };
  }
  function adjustedShotForRuntime(baseParams, drillId = activeDrill()?.id, nodeType = "shot") {
    const params = {
      speedMps: finite(baseParams?.speedMps, 8),
      spinRps: finite(baseParams?.spinRps, 0),
      elevationDeg: finite(baseParams?.elevationDeg, 4),
      aimDeg: finite(baseParams?.aimDeg, 0),
    };
    const owner = getDrill(drillId);
    const referencePose = owner ? drillPose(owner) : currentRobotPose();
    const currentPose = currentRobotPose();
    const poseChanged = poseNeedsCompensation(referencePose, currentPose);
    const referenceCalibration = calibrationAtPose(referencePose);
    const currentCalibration = calibrationAtPose(currentPose);
    const predictionOptions = { serve: nodeType === "serve" };
    const basePrediction = predictTrajectory(params, referenceCalibration, predictionOptions);
    if (!liveTrajectoryTuningIsActive() && !poseChanged) {
      return { params, basePrediction, prediction: basePrediction, landingErrorM: 0, clearanceErrorM: 0, targetClearanceM: basePrediction?.net?.clearanceM ?? null, warnings: [], changed: false, feasible: true, evaluations: 0, poseCompensated: false };
    }
    const cacheKey = JSON.stringify([drillId, nodeType, params, liveTuning, referencePose, currentPose, library.calibration.nova, library.calibration.physics]);
    const cached = liveTuningCache.get(cacheKey);
    if (cached) return cached;
    const result = DrillAdjustments.applyShotTuning(
      params,
      liveTuning,
      candidate => predictTrajectory(candidate, currentCalibration, predictionOptions),
      { ...liveTuningOptions(), basePrediction, forceSolve: poseChanged, preserveClearance: poseChanged }
    );
    result.poseCompensated = poseChanged;
    if (liveTuningCache.size > 120) liveTuningCache.clear();
    liveTuningCache.set(cacheKey, result);
    return result;
  }

  function renderLiveTuning() {
    liveTuning = DrillAdjustments.normalizeTuning(liveTuning);
    for (const key of Object.keys(liveTuning)) {
      document.querySelectorAll(`[data-tuning-output="${key}"]`).forEach(runOutput => {
        runOutput.textContent = formatTuningPercent(liveTuning[key]);
        runOutput.closest(".session-adjustment")?.classList.toggle("active", Math.abs(liveTuning[key]) > 1e-9);
      });
      document.querySelectorAll(`[data-tuning-range="${key}"]`).forEach(range => {
        range.value = String(liveTuning[key]);
        range.setAttribute("aria-valuetext", formatTuningPercent(liveTuning[key]));
      });
    }
    const activeEntries = Object.entries(liveTuning).filter(([, value]) => Math.abs(value) > 1e-9);
    if (els.liveTuningSummary) els.liveTuningSummary.textContent = activeEntries.length ? `${activeEntries.length} active` : "";
  }

  function requestImmediateLiveRetune() {
    liveTuningRevision += 1;
    if (!playbackRunning || calibrationTestRunning) return;
    drillRecordingEvent("shot-live-tuning", { revision:liveTuningRevision, tuning:liveTuning });
    liveRetunePending = true;
    if (liveRetuneTimer) clearTimeout(liveRetuneTimer);
    liveRetuneTimer = setTimeout(() => {
      liveRetuneTimer = null;
      void flushImmediateLiveRetune();
    }, 90);
    els.runStatus.textContent = "Applying live tuning to the continuous stream…";
  }
  function stepLiveTuning(key, delta) {
    if (!(key in liveTuning)) return;
    setLiveTuning(key, liveTuning[key] + delta);
  }
  function setLiveTuning(key, value) {
    if (!(key in liveTuning)) return;
    liveTuning = DrillAdjustments.normalizeTuning({ ...liveTuning, [key]: value });
    liveTuningCache.clear();
    saveLiveTuningPreference();
    requestImmediateLiveRetune();
    renderLiveTuning();
    scheduleRunPreviewRender();
    // Run-mode sliders are high-frequency controls. Rebuilding a hidden shot
    // inspector here can perform thousands of trajectory calculations per
    // input event, even though none of that output is visible on Run.
    if (appView === "editor") renderInspector();
  }

  function resetLiveTuning() {
    liveTuning = { ...DrillAdjustments.DEFAULT_TUNING };
    liveTuningCache.clear();
    saveLiveTuningPreference();
    requestImmediateLiveRetune();
    renderLiveTuning();
    scheduleRunPreviewRender();
    if (appView === "editor") renderInspector();
  }

  function liveTuningInlineHtml(baseParams, nodeType = "shot") {
    if (!liveTrajectoryTuningIsActive()) return "";
    const result = adjustedShotForRuntime(baseParams, activeDrill()?.id, nodeType);
    const shift = Number.isFinite(result.landingErrorM) ? `${fmt(result.landingErrorM * 100,1)} cm` : "unknown";
    return `<div class="live-tuning-inline"><strong>Live tuning is active.</strong> Effective shot: ${fmt(result.params.speedMps,2)} m/s · ${signed(result.params.spinRps,1)} rps · ${signed(result.params.elevationDeg,1)}°. Modeled landing shift: ${shift}. Stored values below are unchanged.</div>`;
  }

  function variationEnvironment(drillId, runtime = false, nodeType = "shot") {
    const drill = getDrill(drillId) || activeDrill();
    const calibration = calibrationAtPose(runtime ? currentRobotPose() : drillPose(drill));
    return {
      calibration,
      evaluate: params => novaFeasiblePrediction(params, calibration, { serve: nodeType === "serve" }),
    };
  }

  function variationFeasibleSamplesKey(node, variation) {
    return JSON.stringify([node?.type, node?.params, variation, library.calibration]);
  }

  function feasibleSamplesFromEnvelope(node, points) {
    const table = predictTrajectory(node.params, null, trajectoryOptionsForNode(node)).table;
    const limit = 256;
    const selected = points.length <= limit ? points : Array.from({ length: limit }, (_, index) =>
      points[Math.round(index * (points.length - 1) / (limit - 1))]);
    return selected.map(point => ({
      params: { ...point.params },
      outcome: [table.length / 2 + point.depth / 100, point.lateral / 100, point.clearance / 100],
    }));
  }

  function variationFeasibleSamples(node, variation) {
    if (!node || !variation?.enabled) return [];
    const cacheKey = variationFeasibleSamplesKey(node, variation);
    const cached = variationFeasibleSamplesCache.get(cacheKey);
    if (cached) return cached;
    const prediction = predictTrajectory(node.params, null, trajectoryOptionsForNode(node));
    const normalized = ShotVariation.normalizeVariation(variation, node.params, prediction.net?.clearanceM);
    const selections = normalized.mode === "launch" ? {
      speed: [normalized.speed.minMps, normalized.speed.maxMps],
      spin: [normalized.spin.minRps, normalized.spin.maxRps],
      elevation: [normalized.launch.minElevationDeg, normalized.launch.maxElevationDeg],
      aim: [normalized.launch.minAimDeg, normalized.launch.maxAimDeg],
    } : intuitiveSelections(node, prediction, normalized);
    // Include deterministic endpoints and midpoints from the active interval.
    // The shared envelope grid is deliberately coarse; using only that grid can
    // make a broad interval appear to contain just the nominal trajectory.
    const matching = shotEnvelopeCloud(node, selections).filter(point => Object.entries(selections).every(([key, range]) =>
      intervalContains(key, point[key], range)));
    // Bound cache size and preparation work while preserving the full region's
    // endpoints through deterministic, even sampling.
    const result = feasibleSamplesFromEnvelope(node, matching);
    if (variationFeasibleSamplesCache.size >= 64) variationFeasibleSamplesCache.clear();
    variationFeasibleSamplesCache.set(cacheKey, result);
    return result;
  }

  function variationCacheEntry(shot, baseParams, runtime = false) {
    if (!shot.variation?.enabled) return null;
    const environment = variationEnvironment(shot.drillId, runtime, shot.nodeType || shot.type);
    const cacheKey = JSON.stringify([runtime, shot.drillId, shot.nodeId, shot.nodeType || shot.type, baseParams, shot.variation, environment.calibration]);
    let entry = shotVariationCache.get(cacheKey);
    if (entry) return entry;
    const drill = getDrill(shot.drillId);
    const node = drill ? getNode(drill, shot.nodeId) : null;
    const prepared = ShotVariation.prepare(baseParams, shot.variation, environment.evaluate, {
      feasibleSamples: variationFeasibleSamples(node, shot.variation),
    });
    entry = { prepared, evaluate: environment.evaluate };
    if (shotVariationCache.size >= 48) shotVariationCache.clear();
    shotVariationCache.set(cacheKey, entry);
    return entry;
  }

  function variedShotParams(shot, baseParams, runtime = false) {
    if (!shot.variation?.enabled) return { params: baseParams, result: null };
    const entry = variationCacheEntry(shot, baseParams, runtime);
    if (!entry?.prepared?.ok) return { params: null, error: entry?.prepared?.reason || "Variation preparation failed." };
    const result = ShotVariation.sample(entry.prepared, entry.evaluate, shotVariationRng, SHOT_VARIATION_SOLVER_OPTIONS);
    return result
      ? { params: result.params, result }
      : { params: null, error: shot.variation.mode === "launch"
        ? "Could not find a playable shot inside the requested launch intervals."
        : "Could not solve a shot inside the requested landing, clearance, speed, and spin ranges." };
  }

  function profileShotVariation(node, count = 12) {
    if (!node?.variation?.enabled) return { ok: false, reason: "Shot variation is not enabled." };
    const owner = allDrills().find(drill => drill.nodes.some(candidate => candidate.id === node.id)) || activeDrill();
    const environment = variationEnvironment(owner?.id, false, node.type);
    const started = performance.now();
    const prepared = ShotVariation.prepare(node.params, node.variation, environment.evaluate, {
      feasibleSamples: variationFeasibleSamples(node, node.variation),
    });
    if (!prepared.ok) return { ok: false, reason: prepared.reason };
    const batch = ShotVariation.sampleMany(prepared, Math.max(1, Math.min(100, Math.round(count))),
      environment.evaluate, ShotVariation.createRng(0x51f15e), SHOT_VARIATION_SOLVER_OPTIONS);
    const elapsedMs = performance.now() - started;
    return {
      ok: batch.results.length > 0,
      reason: batch.results.length ? "" : "No valid shot exists inside the requested intervals.",
      accepted: batch.results.length,
      failed: batch.failures.length,
      elapsedMs,
      preparationMs: prepared.preparedMs,
      evaluations: prepared.evaluations,
      evaluationsPerShot: (prepared.evaluations - (prepared.preparationEvaluations || 0)) / Math.max(1, batch.results.length),
      results: batch.results,
    };
  }

  function timingSpecForEdge(edge) {
    if (!edge) return null;
    return edge.timingMode === "adaptive"
      ? adaptiveTimingSpec(edge.autoSpeedPct)
      : manualTimingSpec(edge.delaySeconds);
  }

  function inheritsRepeaterTiming(source, edge) {
    return source?.type === "counter" && (edge.timingMode === "adaptive"
      ? finite(edge.autoSpeedPct, 100) === 100
      : finite(edge.delaySeconds, 0) === 0);
  }

  function initialTimingForDrill(drill) {
    const start = drill ? getNode(drill, drill.startNodeId) : null;
    if (!start) return adaptiveTimingSpec(100);
    // A leading control node contributes its selected edge during traversal.
    // A ball-first drill reuses its first outgoing connection for loop entry.
    if (!isBallNode(start)) return null;
    return timingSpecForEdge(outgoing(drill, start.id)[0]) || adaptiveTimingSpec(100);
  }

  function compileRobotSet(drillId) {
    const context = { shots: [], transitions: 0, warnings: [] };
    const drill = getDrill(drillId);
    const firstTiming = initialTimingForDrill(drill);
    const result = compileRobotInvocation(drillId, context, [], 0, firstTiming);
    if (!result.ok) throw new Error(result.reason);
    return {
      shots: context.shots,
      trailingDelay: result.pendingDelay,
      trailingTiming: result.pendingTiming,
      warnings: context.warnings,
      transitions: context.transitions,
    };
  }

  function compileRobotInvocation(drillId, context, callStack, incomingDelay, incomingTiming = null) {
    if (callStack.includes(drillId)) return { ok: false, reason: "Recursive sub-drill call blocked.", pendingDelay: incomingDelay, pendingTiming: incomingTiming };
    const drill = getDrill(drillId);
    if (!drill) return { ok: false, reason: "Referenced drill is missing.", pendingDelay: incomingDelay, pendingTiming: incomingTiming };
    let node = getNode(drill, drill.startNodeId);
    const stack = [...callStack, drillId];
    let pendingDelay = Math.max(0, finite(incomingDelay, 0));
    let pendingTiming = incomingTiming;

    // Repeater memory is scoped to this invocation. Every sub-drill call gets
    // a fresh map; calling a sub-drill never resets the parent's map.
    const repeaters = new Map(
      drill.nodes.filter(candidate => candidate.type === "counter")
        .map(repeater => [repeater.id, repeater.startCount])
    );

    while (node) {
      context.transitions += 1;
      if (context.transitions > MAX_TRANSITIONS) {
        return { ok: false, reason: "Transition guard reached; the flow may never end.", pendingDelay, pendingTiming };
      }

      for (const repeater of drill.nodes.filter(candidate => candidate.type === "counter" && candidate.clearOnNodeIds.includes(node.id))) {
        repeaters.set(repeater.id, repeater.startCount);
      }

      let edge = null;
      if (isBallNode(node)) {
        // Keep the compiled traversal immutable and based on stored drill values.
        // Live tuning is layered over every shot later, when the robot execution
        // plan is built. That makes retuning non-destructive and lets a running
        // traversal be re-planned without re-sampling random/counter nodes.
        context.shots.push({
          drillId,
          nodeId: node.id,
          label: node.label,
          nodeType: node.type,
          params: { ...node.params },
          baseParams: { ...node.params },
          variation: node.variation?.enabled ? structuredClone(node.variation) : null,
          tuningApplied: false,
          delayBefore: pendingDelay,
          timingBefore: pendingTiming || manualTimingSpec(pendingDelay),
        });
        pendingDelay = 0;
        pendingTiming = null;
        edge = outgoing(drill, node.id)[0] ?? null;
      } else if (node.type === "random") {
        edge = weightedChoice(outgoing(drill, node.id));
      } else if (node.type === "drill") {
        if (!node.referencedDrillId) return { ok: false, reason: `“${node.label}” has no reusable drill selected.`, pendingDelay, pendingTiming };
        const nestedDrill = getDrill(node.referencedDrillId);
        const nestedStartTiming = pendingTiming || initialTimingForDrill(nestedDrill);
        const nested = compileRobotInvocation(node.referencedDrillId, context, stack, pendingDelay, nestedStartTiming);
        if (!nested.ok) return nested;
        pendingDelay = nested.pendingDelay;
        pendingTiming = nested.pendingTiming;
        edge = outgoing(drill, node.id)[0] ?? null;
      } else if (node.type === "counter") {
        const remaining = repeaters.get(node.id) ?? node.startCount;
        if (remaining > 0) {
          repeaters.set(node.id, remaining - 1);
          edge = edgeForSlot(drill, node.id, "A");
        } else {
          repeaters.set(node.id, node.startCount);
          edge = edgeForSlot(drill, node.id, "B");
        }
      }

      if (!edge) {
        // A repeater that exits to END has no next ball to receive the interval.
        if (node.type === "counter") return { ok: true, reason: "Flow ended", pendingDelay: 0, pendingTiming: null };
        return { ok: true, reason: "Flow ended", pendingDelay, pendingTiming };
      }
      // Store the drill's raw delay. Pace tuning is applied when the execution
      // plan is built, just like speed/spin/clearance tuning.
      if (inheritsRepeaterTiming(node, edge)) {
        pendingTiming ??= adaptiveTimingSpec(100);
      } else if (edge.timingMode === "adaptive") {
        pendingTiming = adaptiveTimingSpec(edge.autoSpeedPct);
        pendingDelay = 0;
      } else if (finite(edge.delaySeconds, 0) > 0 || !pendingTiming) {
        pendingDelay = Math.max(0, finite(edge.delaySeconds, 0));
        pendingTiming = manualTimingSpec(pendingDelay);
      }
      node = getNode(drill, edge.target);
      if (!node) return { ok: false, reason: "A connection points to a missing node.", pendingDelay, pendingTiming };
    }

    return { ok: true, reason: "Flow ended", pendingDelay, pendingTiming };
  }

  function robotShotPreflight(shot) {
    const c = library.calibration;
    const estimate = estimatedNovaSettings(shot.params, c);
    const errors = [];
    const warnings = [];
    const hardwareRange = LaunchModel.hardwareSpeedRange(c.nova.speedModel);
    if (shot.params.elevationDeg < NOVA_LIMITS.pitchDegMin - 1e-6 || shot.params.elevationDeg > NOVA_LIMITS.pitchDegMax + 1e-6) {
      errors.push(`“${shot.label}”: elevation ${fmt(shot.params.elevationDeg,1)}° is outside the firmware pitch range ${NOVA_LIMITS.pitchDegMin}…${NOVA_LIMITS.pitchDegMax}°.`);
    }
    if (shot.params.aimDeg < NOVA_LIMITS.yawDegMin - 1e-6 || shot.params.aimDeg > NOVA_LIMITS.yawDegMax + 1e-6) {
      errors.push(`“${shot.label}”: aim ${fmt(shot.params.aimDeg,1)}° is outside the firmware yaw range ${NOVA_LIMITS.yawDegMin}…${NOVA_LIMITS.yawDegMax}°.`);
    }
    if (estimate.upDownLimited && !estimate.pitchFirmwareLimited) {
      warnings.push(`“${shot.label}”: elevation exceeds the calibrated up/down actuator travel; the actuator command is clipped.`);
    }
    if (estimate.placementLimited && !estimate.yawFirmwareLimited) {
      warnings.push(`“${shot.label}”: aim exceeds the calibrated placement actuator travel; the actuator command is clipped.`);
    }
    if (estimate.speedExtrapolated && estimate.calibratedRange) {
      warnings.push(`“${shot.label}”: ${fmt(shot.params.speedMps,1)} m/s is outside the measured calibration range (${fmt(estimate.calibratedRange.minMps,1)}…${fmt(estimate.calibratedRange.maxMps,1)} m/s); the same affine line is extrapolated.`);
    }
    if (estimate.baseRawLimited) {
      warnings.push(`“${shot.label}”: requested speed needs a base raw input outside ${hardwareRange.minRaw}…${hardwareRange.maxRaw}; the base command is clipped at the boundary.`);
    }
    if (estimate.wheelRawLimited) {
      warnings.push(`“${shot.label}”: the spin differential pushes an individual wheel outside ${NOVA_LIMITS.wheelRawMin}…${NOVA_LIMITS.wheelRawMax} raw; individual wheel commands are clipped.`);
    }
    if (estimate.limited) {
      warnings.push(`“${shot.label}”: requested ${fmt(Math.abs(shot.params.spinRps),1)} rps exceeds the calibrated ${fmt(estimate.maxSpinRps,1)} rps capacity at this speed; spin is clamped.`);
    }
    return { estimate, errors, warnings };
  }
  function novaFrequencyForDelay(delaySeconds) {
    const desired = Math.max(0, finite(delaySeconds, 0));
    const minDelay = 1 / NOVA_LIMITS.frequencyHzMax;
    const maxDelay = 1 / NOVA_LIMITS.frequencyHzMin;
    const encodedDelay = clamp(desired || minDelay, minDelay, maxDelay, minDelay);
    return {
      desiredDelay: desired,
      encodedDelay,
      frequencyHz: Protocol.frequencyHzFromDelaySeconds(encodedDelay),
      tooFast: desired > 0 && desired < minDelay - 1e-6,
      tooSlow: desired > maxDelay + 1e-6,
      extraHostDelay: desired > maxDelay ? desired - maxDelay : 0,
    };
  }

  function timingContactForShot(shot, prediction = null) {
    let trajectory = prediction || predictTrajectory(
      shot.params,
      calibrationAtPose(currentRobotPose()),
      { serve: shot.nodeType === "serve", includePostBounce: true }
    );
    let arc = shot.nodeType === "serve" ? trajectory.thirdArcPoints : trajectory.postBouncePoints;
    if (!arc?.length) {
      trajectory = predictTrajectory(
        shot.params,
        calibrationAtPose(currentRobotPose()),
        { serve: shot.nodeType === "serve", includePostBounce: true }
      );
      arc = shot.nodeType === "serve" ? trajectory.thirdArcPoints : trajectory.postBouncePoints;
    }
    const playable = (arc || []).filter(point => Number.isFinite(point?.t) && Number.isFinite(point?.z));
    const apex = playable.reduce((best, point) => !best || point.z > best.z ? point : best, null);
    if (!apex) return null;
    return {
      x: apex.x,
      y: apex.y,
      z: apex.z,
      t: apex.t,
      speedMps: shot.params.speedMps,
      spinRps: shot.params.spinRps,
    };
  }

  function adaptiveDelayForPreparedShot(prepared, current, timingSpec) {
    const previous = prepared.at(-1);
    if (!previous) {
      const initial = current.nodeType === "serve"
        ? .67 + activePlayerModel().servePreparationSeconds
        : 1;
      return initial / Math.max(.1, finite(timingSpec?.speedPct, 100) / 100);
    }
    return AdaptiveTiming.delaySeconds({
      previousContact: prepared.length > 1 ? prepared.at(-2).timingContact : null,
      contactA: previous.timingContact,
      contactB: current.timingContact,
      targetType: current.nodeType,
      table: library.calibration.table,
      playerModel: activePlayerModel(),
      edgeSpeedPct: timingSpec?.speedPct,
    });
  }

  function timingHistorySnapshot(shots = []) {
    return shots.slice(-2).flatMap(shot => shot?.timingContact ? [{
      timingContact: { ...shot.timingContact },
    }] : []);
  }

  function timingHistoryAfter(history, shots = []) {
    return timingHistorySnapshot([...timingHistorySnapshot(history), ...shots]);
  }

  function buildRobotExecutionPlan(compiled, { maxBatchSize = NOVA_SEQUENCE_RECORD_LIMIT, initialTimingHistory = [] } = {}) {
    if (!Protocol) throw new Error("Protocol module is unavailable");
    if (!compiled.shots.length) throw new Error("This traversal contains no shots to send to the robot.");

    const warnings = [...compiled.warnings];
    const errors = [];
    const prepared = [];
    let timingHistory = timingHistorySnapshot(initialTimingHistory);
    const batchLimit = Math.max(1, Math.min(NOVA_SEQUENCE_RECORD_LIMIT, Math.trunc(finite(maxBatchSize, NOVA_SEQUENCE_RECORD_LIMIT)) || NOVA_SEQUENCE_RECORD_LIMIT));

    for (let index = 0; index < compiled.shots.length; index += 1) {
      const baseShot = compiled.shots[index];
      // Pose compensation and every active live modifier share one solve. This
      // avoids order-dependent stacking and uses each sub-drill's authored pose.
      const directPrediction = baseShot.skipRuntimeAdjustments
        ? predictTrajectory(baseShot.params, calibrationAtPose(currentRobotPose()), { serve: baseShot.nodeType === "serve" })
        : null;
      const adjusted = baseShot.skipRuntimeAdjustments
        ? { params: { ...baseShot.params }, basePrediction: directPrediction, prediction: directPrediction, warnings: [], changed: false, feasible: true, evaluations: 0 }
        : adjustedShotForRuntime(baseShot.params, baseShot.drillId, baseShot.nodeType);
      const runtimeVariationShot = baseShot.variation?.enabled
        ? { ...baseShot, variation: variationShiftedToEffectiveShot(baseShot.variation, baseShot.params, adjusted) }
        : baseShot;
      const variation = baseShot.skipRuntimeAdjustments
        ? { params: adjusted.params, result: null }
        : variedShotParams(runtimeVariationShot, adjusted.params, true);
      if (variation.error) {
        throw new Error(`“${baseShot.label}”: ${variation.error}`);
      }
      const shot = {
        ...baseShot,
        params: { ...(variation.params || adjusted.params) },
        baseParams: { ...baseShot.params },
        tuningApplied: adjusted.changed,
        variationApplied: Boolean(variation.result),
        variationResult: variation.result || null,
      };
      const runtimePrediction = variation.result?.prediction || adjusted.prediction
        || predictTrajectory(shot.params, calibrationAtPose(currentRobotPose()), { serve: shot.nodeType === "serve", includePostBounce: true });
      shot.timingContact = timingContactForShot(shot, runtimePrediction);
      if (adjusted.warnings?.length) warnings.push(...adjusted.warnings.map(message => `“${shot.label}”: ${message}`));
      if (!adjusted.feasible) warnings.push(`“${shot.label}”: the requested pose/live adjustment could not preserve its modeled landing closely enough; the closest representable result will be sent.`);
      const trajectoryWarning = trajectoryPlanWarning(shot.label, runtimePrediction);
      if (trajectoryWarning) warnings.push(trajectoryWarning);
      const preflight = robotShotPreflight(shot);
      errors.push(...preflight.errors);
      warnings.push(...preflight.warnings);

      // The fifth 32-bit field is frequency in Hz. Community stopwatch data
      // shows the pre-pause before this ball is 1/f: 0.5..1.5 Hz corresponds
      // to 2.00..0.667 s. Edge delays are therefore attached to the TARGET
      // shot, not the source shot. Pace is a runtime layer too.
      const timingSpec = baseShot.timingSpec || baseShot.timingBefore || manualTimingSpec(baseShot.delayBefore);
      const modeledDelay = timingSpec.mode === "adaptive"
        ? adaptiveDelayForPreparedShot(timingHistory, shot, timingSpec) + Math.max(0, finite(baseShot.delayBefore, 0))
        : Math.max(finite(timingSpec.delaySeconds, 0), finite(baseShot.delayBefore, 0));
      const timing = novaFrequencyForDelay(tunedDelaySeconds(modeledDelay));
      if (index > 0 && timing.tooFast) {
        warnings.push(`“${compiled.shots[index - 1].label}” → “${shot.label}”: ${fmt(timing.desiredDelay,2)} s is faster than the Nova timing range; ${fmt(timing.encodedDelay,3)} s will be used.`);
      }
      if (index > 0 && timing.tooSlow) {
        warnings.push(`“${compiled.shots[index - 1].label}” → “${shot.label}”: ${fmt(timing.desiredDelay,2)} s exceeds the Nova's 2.00 s per-ball pre-pause; the flow will split batches and wait the remaining ${fmt(timing.extraHostDelay,2)} s in the controller.`);
      }

      const wheelA = Math.trunc(clamp(preflight.estimate.wheelA, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, NOVA_LIMITS.wheelRawMin));
      const wheelB = Math.trunc(clamp(preflight.estimate.wheelB, NOVA_LIMITS.wheelRawMin, NOVA_LIMITS.wheelRawMax, NOVA_LIMITS.wheelRawMin));
      const record = Protocol.packBallRecord({
        wheelA,
        wheelB,
        pitchDeg: shot.params.elevationDeg,
        yawDeg: shot.params.aimDeg,
        frequencyHz: timing.frequencyHz,
        count: 1,
      });
      const preparedShot = {
        ...shot,
        sourceIndex: Number.isInteger(baseShot.sourceIndex) ? baseShot.sourceIndex : index,
        wheelA,
        wheelB,
        frequencyHz: timing.frequencyHz,
        encodedDelay: timing.encodedDelay,
        desiredDelay: timing.desiredDelay,
        timingMode: timingSpec.mode,
        timingSpec,
        timingHistoryBefore: timingHistorySnapshot(timingHistory),
        forceBoundaryBefore: index > 0 && timing.tooSlow,
        hostDelayBefore: timing.extraHostDelay,
        record,
      };
      prepared.push(preparedShot);
      timingHistory = timingHistoryAfter(timingHistory, [preparedShot]);
    }

    if (![0, 4].includes(library.calibration.rotationType)) {
      errors.push(`Physical head orientation type ${library.calibration.rotationType} is not enabled for real Play yet. Use standard topspin/underspin type 0 or reversed-wheels type 4; the side/mixed spin axes still need physical verification.`);
    }
    if (errors.length) throw new Error(errors.join(" "));

    const batches = [];
    let current = [];
    let pendingHostDelay = 0;

    const flush = () => {
      if (!current.length) return;
      const packet = Protocol.buildStartPacket(current.map(item => item.record), {
        mode: 1,   // one-run/repetition packet used by the working community client
        value: 1,
        sequence: 0,
      });
      const encodedSeconds = current.reduce((sum, item) => sum + item.encodedDelay, 0);
      batches.push({
        shots: current,
        packet,
        liveUpdatePacket: Protocol.buildLiveAdjustPacket(current.map(item => item.record)),
        encodedSeconds,
        hostDelayBefore: pendingHostDelay,
        timingHistoryBefore: timingHistorySnapshot(current[0]?.timingHistoryBefore),
        tuningRevision: liveTuningRevision,
      });
      current = [];
      pendingHostDelay = 0;
    };

    for (const shot of prepared) {
      if (shot.forceBoundaryBefore && current.length) {
        flush();
        pendingHostDelay = shot.hostDelayBefore;
      }
      if (current.length >= batchLimit) {
        flush();
      }
      // For a long delay before the first shot, wait before starting the first
      // batch, then let the record's 0.5 Hz pre-pause provide the final 2 s.
      if (!batches.length && !current.length && shot.hostDelayBefore > 0) {
        pendingHostDelay = shot.hostDelayBefore;
      }
      current.push(shot);
    }
    flush();

    if (prepared.length > batchLimit) {
      warnings.push(batchLimit === 1
        ? "Verified streaming is active: the next ball is loaded into one running Nova slot after each ball event, without a Ready/Start boundary."
        : `This sequence exceeds the ${batchLimit}-record transport window and is split there. Ordinary set boundaries do not cause STOP/START.`);
    }

    return {
      trailingDelay: tunedDelaySeconds(compiled.trailingDelay),
      batches,
      warnings: [...new Set(warnings)],
      shotCount: prepared.length,
    };
  }

  function rebuildPlaybackBatchForLiveTuning(batch, timingHistory = batch.timingHistoryBefore) {
    const sourceShots = batch.shots.map(shot => ({
      ...shot,
      params: { ...shot.baseParams },
      baseParams: { ...shot.baseParams },
      record: undefined,
      // Rebuild from authored timing. desiredDelay already includes the previous
      // Pace value and must never be fed through live Pace a second time.
      timingBefore: shot.timingSpec || shot.timingBefore || manualTimingSpec(shot.delayBefore),
    }));
    const rebuilt = buildRobotExecutionPlan({ shots: sourceShots, warnings: [], trailingDelay: 0 }, {
      maxBatchSize: NOVA_SEQUENCE_RECORD_LIMIT,
      initialTimingHistory: timingHistorySnapshot(timingHistory),
    });
    const shots = rebuilt.batches.flatMap(item => item.shots);
    if (shots.length !== batch.shots.length) {
      throw new Error(`live adjustment rebuilt ${shots.length} records for a ${batch.shots.length}-record sequence`);
    }
    if (rebuilt.batches.length > 1) {
      rebuilt.warnings.push("The slower live pace needs a host-side delay that cannot be inserted into an already-running sequence; this buffer uses the Nova's slowest encoded pace.");
    }
    const records = shots.map(shot => shot.record);
    return {
      ...batch,
      shots,
      packet: Protocol.buildStartPacket(records, { mode: 1, value: 1, sequence: 0 }),
      liveUpdatePacket: Protocol.buildLiveAdjustPacket(records),
      encodedSeconds: shots.reduce((sum, shot) => sum + shot.encodedDelay, 0),
      hostDelayBefore: rebuilt.batches[0]?.hostDelayBefore ?? batch.hostDelayBefore,
      timingHistoryBefore: timingHistorySnapshot(timingHistory),
      tuningRevision: liveTuningRevision,
      retuneWarnings: rebuilt.warnings,
    };
  }

  function enqueuePlaybackUpdate(task) {
    const run = playbackUpdateLock.catch(() => {}).then(task);
    playbackUpdateLock = run.catch(() => {});
    return run;
  }

  async function flushImmediateLiveRetune() {
    if (liveRetuneInFlight) return;
    liveRetuneInFlight = true;
    try {
      while (liveRetunePending && playbackRunning && !calibrationTestRunning) {
        liveRetunePending = false;
        const revision = liveTuningRevision;
        const context = playbackLiveContext;
        if (!context || context.token !== playbackToken) {
          els.runStatus.textContent = "Live tuning will apply to the next shot pack.";
          break;
        }

        await enqueuePlaybackUpdate(async () => {
          if (playbackLiveContext !== context || !playbackRunning || context.token !== playbackToken) return;
          const original = context.currentBatch;
          if (!original) return;
          const remainingFraction = clamp((context.expectedEndAt - performance.now()) / Math.max(1, original.encodedSeconds * 1000), 0, 1, 0);
          const replacement = rebuildPlaybackBatchForLiveTuning(original, context.timingHistory);
          await robot.updateActiveSequence(replacement.liveUpdatePacket, {
            description: "live-tuned active streaming slot",
          });
          if (playbackLiveContext !== context || !playbackRunning || context.token !== playbackToken) return;
          if (context.currentBatch === original) {
            context.currentBatch = replacement;
            context.expectedEndAt = performance.now() + replacement.encodedSeconds * remainingFraction * 1000;
          }
          if (replacement.retuneWarnings?.length) robot.log(`Live tuning warning: ${replacement.retuneWarnings[0]}`, "warn");
          els.runStatus.textContent = "Live tuning applied to the active streaming slot.";
        });
        if (revision !== liveTuningRevision) liveRetunePending = true;
      }
    } catch (error) {
      robot?.log(`Live tuning update failed: ${error.message}`, "warn");
      els.runStatus.textContent = "Live tuning will apply to the next shot pack.";
    } finally {
      liveRetuneInFlight = false;
      if (liveRetunePending && playbackRunning && !liveRetuneTimer) {
        liveRetuneTimer = setTimeout(() => {
          liveRetuneTimer = null;
          void flushImmediateLiveRetune();
        }, 90);
      }
    }
  }

  function buildCalibrationTestExecutionPlan(params = library.calibration.testShot, label = "Calibration test shot") {
    const c = library.calibration;
    return buildRobotExecutionPlan({
      shots: [{
        drillId: "__calibration__",
        nodeId: "__test_shot__",
        label,
        params: { ...params },
        skipRuntimeAdjustments: true,
        delayBefore: 0,
      }],
      warnings: [],
      trailingDelay: 0,
    });
  }

  function renderCalibrationTestShotPanel() {
    if (!els.testShotConnectionState || !els.testShotWireSummary || !els.simulateTestShotBtn) return;

    const snapshot = robot?.snapshot() || {
      connected: false,
      authenticated: false,
      browserSupported: false,
      ready: false,
      phase: "unavailable",
      wireState: null,
      stateName: "Unknown",
    };

    let plan = null;
    let planError = "";
    try {
      plan = buildCalibrationTestExecutionPlan();
    } catch (error) {
      planError = error instanceof Error ? error.message : String(error);
    }

    if (plan?.batches?.length) {
      const shot = plan.batches[0].shots[0];
      const estimate = estimatedNovaSettings(library.calibration.testShot);
      els.testShotWireSummary.innerHTML = `
        <span><strong>Nova speed</strong> ${fmt(estimate.speedLevel,2)}</span>
        <span><strong>Nova spin</strong> ${signed(estimate.spinLevel,2)}</span>
        <span><strong>Wheel A</strong> ${shot.wheelA} raw</span>
        <span><strong>Wheel B</strong> ${shot.wheelB} raw</span>
        <span><strong>Pitch</strong> ${signed(shot.params.elevationDeg,1)}°</span>
        <span><strong>Yaw</strong> ${signed(shot.params.aimDeg,1)}°</span>
        <span><strong>Pre-pause</strong> ${fmt(shot.encodedDelay,3)} s</span>
        <span><strong>Frequency</strong> ${fmt(shot.frequencyHz,3)} Hz</span>
        <span><strong>Count</strong> 1 ball</span>`;
    } else {
      els.testShotWireSummary.textContent = planError || "Unable to build the physical command.";
    }

    els.simulateTestShotBtn.classList.toggle("running", calibrationTestRunning);

    if (calibrationTestRunning) {
      els.simulateTestShotBtn.disabled = false;
      els.simulateTestShotBtn.textContent = "Stop test shot";
      els.testShotConnectionState.textContent = calibrationTestMessage || "Preparing or serving one physical test ball…";
      return;
    }

    if (playbackRunning || robotIsActive()) {
      els.simulateTestShotBtn.disabled = true;
      els.simulateTestShotBtn.textContent = "Nova busy";
      els.testShotConnectionState.textContent = "Stop the current drill or robot activity before firing a calibration shot.";
      return;
    }

    if (planError) {
      els.simulateTestShotBtn.disabled = true;
      els.simulateTestShotBtn.textContent = "Test shot unavailable";
      els.testShotConnectionState.textContent = planError;
      return;
    }

    if (!snapshot.browserSupported && !snapshot.connected) {
      els.simulateTestShotBtn.disabled = false;
      els.simulateTestShotBtn.textContent = "Connection help";
      els.testShotConnectionState.textContent = browserBluetoothInstructions();
      return;
    }

    els.simulateTestShotBtn.disabled = false;
    if (!snapshot.connected) {
      els.simulateTestShotBtn.textContent = "Connect & fire one test ball";
      els.testShotConnectionState.textContent = calibrationTestMessage || "The button will open the Nova chooser, authenticate, wait for Ready, then fire exactly one ball.";
    } else if (!snapshot.authenticated) {
      els.simulateTestShotBtn.textContent = "Preparing Nova…";
      els.testShotConnectionState.textContent = calibrationTestMessage || "Connected; waiting for authentication.";
    } else if (snapshot.ready) {
      els.simulateTestShotBtn.textContent = "Fire one test ball";
      els.testShotConnectionState.textContent = calibrationTestMessage || "Nova Ready. The preview above and the wire settings below use the same calibration values.";
    } else {
      els.simulateTestShotBtn.textContent = "Fire when Ready";
      els.testShotConnectionState.textContent = calibrationTestMessage || `Nova is ${snapshot.stateName}; the controller will only Start after Ready.`;
    }
  }

  async function runCalibrationTestShot(params = library.calibration.testShot, label = "Calibration test shot", onComplete = null) {
    if (calibrationTestRunning) {
      await stopPlayback();
      return;
    }
    if (playbackRunning || robotIsActive()) {
      toast("Stop the current drill before firing a calibration test shot.");
      return;
    }
    if (!robot) {
      calibrationTestMessage = "Robot controller module is unavailable.";
      renderCalibrationTestShotPanel();
      toast(calibrationTestMessage);
      return;
    }

    let plan;
    try {
      plan = buildCalibrationTestExecutionPlan(params, label);
    } catch (error) {
      calibrationTestMessage = error instanceof Error ? error.message : String(error);
      renderCalibrationTestShotPanel();
      toast(calibrationTestMessage);
      return;
    }

    playbackToken += 1;
    const token = playbackToken;
    calibrationTestRunning = true;
    armRobotIdleStop();
    noteRobotUse();
    calibrationTestMessage = robot.connected ? "Waiting for Nova Ready…" : "Opening Nova chooser…";
    updatePlayButton();
    renderCalibrationTestShotPanel();

    try {
      if (!robot.connected || !robot.authenticated) {
        calibrationTestRunning = false;
        requestRobotConnection(label, () => runCalibrationTestShot(params, label, onComplete));
        return;
      }

      calibrationTestMessage = "Checking Nova state…";
      renderCalibrationTestShotPanel();
      await robot.ensureReadyForStart();
      if (!calibrationTestRunning || token !== playbackToken) return;

      if (plan.warnings.length) {
        plan.warnings.forEach(message => robot.log(`Calibration test warning: ${message}`, "warn"));
        toast(plan.warnings[0]);
      }

      const batch = plan.batches[0];
      const shot = batch.shots[0];
      calibrationTestMessage = `Serving one ball · A ${shot.wheelA} raw · B ${shot.wheelB} raw`;
      renderCalibrationTestShotPanel();

      const timeoutMs = Math.max(20000, Math.ceil((batch.encodedSeconds + 12) * 1000));
      await robot.startBatch(batch.packet, {
        timeoutMs,
        expectedDurationMs: batch.encodedSeconds * 1000,
        description: `${label} (${fmt(shot.params.speedMps,1)} m/s, ${signed(shot.params.spinRps,1)} rps)`,
        shouldStart: () => calibrationTestRunning && token === playbackToken,
      });

      if (!calibrationTestRunning || token !== playbackToken) return;
      calibrationTestMessage = "Test shot complete · Nova Ready";
      toast(`${label} complete · Nova Ready`);
      if (typeof onComplete === "function") onComplete();
    } catch (error) {
      if (token === playbackToken) {
        calibrationTestMessage = `Test shot stopped: ${error instanceof Error ? error.message : String(error)}`;
        toast(calibrationTestMessage);
        if (robot.connected && robotIsActive()) {
          await robot.stopAndWaitFree().catch(stopError => {
            robot.log(`Calibration test cleanup Stop was not confirmed: ${stopError.message}`, "error");
          });
        }
      }
    } finally {
      if (token === playbackToken) {
        calibrationTestRunning = false;
        updatePlayButton();
        updateRobotUI();
        renderCalibrationTestShotPanel();
        if (robot?.connected) noteRobotUse();
      }
    }
  }

  function compilePlaybackWindow(drill, completedSets, configuredSets, infinite, carryDelay = 0, maxRecords = NOVA_SEQUENCE_RECORD_LIMIT) {
    const shots = [];
    const warnings = [];
    let setsIncluded = 0;
    let trailingDelay = 0;
    let nextCarryDelay = Math.max(0, finite(carryDelay, 0));
    const limit = Math.max(1, Math.min(NOVA_SEQUENCE_RECORD_LIMIT, Math.trunc(maxRecords) || NOVA_SEQUENCE_RECORD_LIMIT));

    while ((infinite || completedSets + setsIncluded < configuredSets) && shots.length < limit) {
      const compiled = compileRobotSet(drill.id);
      if (!compiled.shots.length) break;
      if (shots.length && shots.length + compiled.shots.length > limit) break;
      const setNumber = completedSets + setsIncluded + 1;
      const setShots = compiled.shots.map((shot, index) => ({
        ...shot,
        logicalSet: setNumber,
        delayBefore: Math.max(0, finite(shot.delayBefore, 0)) + (index === 0 ? nextCarryDelay : 0),
      }));
      shots.push(...setShots);
      warnings.push(...compiled.warnings);
      setsIncluded += 1;
      trailingDelay = Math.max(0, finite(compiled.trailingDelay, 0));
      nextCarryDelay = trailingDelay + Math.max(0, finite(drill.settings.delayBetweenSets, 0));
      if (shots.length >= limit) break;
    }
    return { shots, warnings, setsIncluded, trailingDelay, nextCarryDelay };
  }

  async function startPlayback(options) {
    options = options || {};
    if (playbackRunning || drillRecordingRun || stopPromise) return;
    analysisLog("playback-request", { action:"start", drillId:activeDrill()?.id || null, purpose:options.purpose || "run" });
    els.runStatus.textContent = "Checking drill and robot…";
    if (calibrationTestRunning) { els.runStatus.textContent = "Stop the calibration test shot first"; toast("Stop the calibration test shot first."); return; }
    const drill = activeDrill();
    if (!drill) { els.runStatus.textContent = "Choose a drill first"; return; }
    const validation = validateDrill(drill);
    if (!validation.valid) { els.runStatus.textContent = "Fix drill errors before playing"; toast("Fix drill errors before playing."); return; }
    if (validation.trajectoryWarnings.length) {
      const acknowledgementKey = trajectoryWarningAcknowledgementKey(drill, validation.trajectoryWarnings);
      if (options.automation) acknowledgedTrajectoryWarnings.add(acknowledgementKey);
      if (!acknowledgedTrajectoryWarnings.has(acknowledgementKey)) {
        els.runStatus.textContent = "Waiting for trajectory confirmation…";
        askConfirm(
          "Play despite trajectory warning?",
          trajectoryWarningAcknowledgementText(validation.trajectoryWarnings),
          () => { acknowledgedTrajectoryWarnings.add(acknowledgementKey); void startPlayback(options); },
          {
            actionLabel: "Play anyway",
            actionClass: "primary",
            onCancel:options.purpose === "balanced-dataset" ? () => { void shotDatasetFinalizeAction?.("trajectory-warning-canceled"); } : null,
          }
        );
        return;
      }
    }
    if (options.automation) poseStaleAcknowledged = true;
    if (!poseStaleAcknowledged && PoseCalibration.isStale(currentPoseSession())) {
      els.runStatus.textContent = "Waiting for robot-position confirmation…";
      askConfirm(
        "Check the robot position?",
        "This saved position has not been used or checked in two weeks. If the robot may have moved, cancel and choose Update pose. Otherwise continue with the saved position.",
        () => { poseStaleAcknowledged = true; void startPlayback(options); },
        {
          actionLabel: "Continue with saved pose",
          actionClass: "primary",
          onCancel:options.purpose === "balanced-dataset" ? () => { void shotDatasetFinalizeAction?.("pose-confirmation-canceled"); } : null,
        }
      );
      return;
    }
    if (!robot) { els.runStatus.textContent = "Robot controller unavailable"; toast("Robot controller module did not load."); return; }
    if (!robot.connected || !robot.authenticated) {
      els.runStatus.textContent = "Looking for Nova…";
      requestRobotConnection(options.purpose === "balanced-dataset" ? "Record dataset" : "Play drill", () => startPlayback(options));
      return;
    }

    if (typeof options.onReady === "function") {
      try {
        await options.onReady();
      } catch (error) {
        els.runStatus.textContent = `Could not prepare playback: ${error.message}`;
        toast(error.message);
        return;
      }
    }
    if (playbackRunning || drillRecordingRun || stopPromise) return;

    let recording = null;
    const requested = options.drillRecording || (options.useDrillRecording && drillRecordingArmed ? drillRecordingConfig : null);
    if (requested && Object.values(requested.streams).some(Boolean)) {
      try {
        recording = await prepareDrillRecording(drill, requested, options);
      } catch (error) {
        els.runStatus.textContent = error.message;
        if (!options.automation && error.message !== "Recording setup canceled.") {
          askConfirm("Recording couldn’t start", error.message,
            () => { if (activeDrill()?.id === drill.id) void startPlayback({ ...options, useDrillRecording:false, drillRecording:null }); },
            { actionLabel:"Run anyway", actionClass:"primary" });
        }
        return;
      }
      if (recording.stopRequested || !robot.connected || !robot.authenticated || activeDrill()?.id !== drill.id) {
        await finishDrillRecording(recording, recording.endReason || "canceled");
        return;
      }
    }

    playbackToken += 1;
    const token = playbackToken;
    playbackRunning = true;
    const requestedSets = Math.max(0, Math.trunc(finite(options.finiteSets, 0)));
    analysisLog("playback-start", { drillId:drill.id, name:drill.name, purpose:options.purpose || "run", finiteSets:requestedSets || null });
    armRobotIdleStop();
    noteRobotUse();
    liveRetunePending = false;
    if (liveRetuneTimer) clearTimeout(liveRetuneTimer);
    liveRetuneTimer = null;
    playbackLiveContext = null;
    activeNodeRef = null;
    activeEdgeRef = null;
    runtimeCounterDisplay = new Map();
    els.runStatus.textContent = "Preparing the first ball…";
    updatePlayButton();
    currentPoseSession().lastRobotUseAt = new Date().toISOString();
    saveLibrary();

    // Ordinary Run remains continuous. Developer capture may request an exact
    // finite number of graph traversals so recording has a deterministic end.
    const configured = requestedSets;
    const infinite = configured === 0;
    let completed = 0;
    let planned = 0;
    let completedTimingHistory = [];
    let carryDelay = 0;
    let pendingBatches = [];
    let deferredBatch = null;
    let warningsShown = false;

    const reportWarnings = warnings => {
      if (warningsShown || !warnings.length) return;
      warningsShown = true;
      warnings.forEach(message => robot.log(`Plan warning: ${message}`, "warn"));
      toast(warnings[0]);
    };
    const planMore = (initialTimingHistory = completedTimingHistory) => {
      if (!infinite && planned >= configured) return false;
      runtimeCounterDisplay = new Map();
      const window = compilePlaybackWindow(drill, planned, configured, infinite, carryDelay, NOVA_SEQUENCE_RECORD_LIMIT);
      if (!window.shots.length || !window.setsIncluded) throw new Error("The drill produced no playable shots.");
      const plan = buildRobotExecutionPlan({ shots: window.shots, warnings: window.warnings, trailingDelay: 0 }, {
        maxBatchSize: 1,
        initialTimingHistory: timingHistorySnapshot(initialTimingHistory),
      });
      for (let index = 0; index < plan.batches.length; index += 1) {
        const batch = plan.batches[index];
        const lastSet = batch.shots.at(-1)?.logicalSet ?? null;
        const sameSetContinues = lastSet != null && plan.batches.slice(index + 1).some(next => next.shots.some(shot => shot.logicalSet === lastSet));
        batch.completedSetThrough = sameSetContinues ? null : lastSet;
      }
      pendingBatches.push(...plan.batches);
      planned += window.setsIncluded;
      carryDelay = window.nextCarryDelay;
      reportWarnings(plan.warnings);
      return true;
    };
    const takeNextBatch = (timingHistory = completedTimingHistory) => {
      if (deferredBatch) {
        const batch = deferredBatch;
        deferredBatch = null;
        if (batch.tuningRevision === liveTuningRevision) return batch;
        const replacement = rebuildPlaybackBatchForLiveTuning(batch, timingHistory);
        if (replacement.retuneWarnings?.length) reportWarnings(replacement.retuneWarnings);
        return replacement;
      }
      while (!pendingBatches.length) {
        if (!planMore(timingHistory)) return null;
      }
      let batch = pendingBatches.shift();
      if (batch.tuningRevision !== liveTuningRevision) {
        batch = rebuildPlaybackBatchForLiveTuning(batch, timingHistory);
        if (batch.retuneWarnings?.length) reportWarnings(batch.retuneWarnings);
      }
      return batch;
    };
    const takeFiniteSegment = () => {
      let projectedTimingHistory = timingHistorySnapshot(completedTimingHistory);
      const first = takeNextBatch(projectedTimingHistory);
      if (!first) return null;
      const batches = [first];
      projectedTimingHistory = timingHistoryAfter(projectedTimingHistory, first.shots);
      while (batches.length < NOVA_STREAM_COMBO_LIMIT) {
        const candidate = takeNextBatch(projectedTimingHistory);
        if (!candidate) break;
        if (candidate.hostDelayBefore > 0) {
          deferredBatch = candidate;
          break;
        }
        batches.push(candidate);
        projectedTimingHistory = timingHistoryAfter(projectedTimingHistory, candidate.shots);
      }
      return { batches, hostDelayBefore: first.hostDelayBefore };
    };
    const markBatchComplete = batch => {
      completedTimingHistory = timingHistoryAfter(completedTimingHistory, batch.shots);
      if (Number.isFinite(batch.completedSetThrough)) completed = Math.max(completed, batch.completedSetThrough);
      updateProgress(completed, configured, infinite, `${completed} loop${completed === 1 ? "" : "s"} completed`);
    };
    const showActiveBatch = (batch, message) => {
      const firstShot = batch.shots[0];
      activeNodeRef = { drillId: firstShot.drillId, nodeId: firstShot.nodeId };
      activeEdgeRef = null;
      if (firstShot.drillId === activeDrill()?.id) renderGraph();
      const firstSet = firstShot.logicalSet || completed + 1;
      const lastSet = batch.shots.at(-1)?.logicalSet || firstSet;
      const setText = firstSet === lastSet ? `set ${firstSet}` : `sets ${firstSet}–${lastSet}`;
      els.runStatus.textContent = `${setText} · ${message} · ${batch.shots.length} ball${batch.shots.length === 1 ? "" : "s"}`;
      shotAnalysisExpectedShot = analysisShotSnapshot(firstShot);
      analysisLog("shot-active", shotAnalysisExpectedShot);
      return setText;
    };
    const retuneIfNeeded = (batch, timingHistory = completedTimingHistory) => {
      if (batch.tuningRevision === liveTuningRevision) return batch;
      const replacement = rebuildPlaybackBatchForLiveTuning(batch, timingHistory);
      if (replacement.retuneWarnings?.length) reportWarnings(replacement.retuneWarnings);
      return replacement;
    };
    const retuneBatchSequence = batches => {
      let projectedTimingHistory = timingHistorySnapshot(completedTimingHistory);
      return batches.map(batch => {
        const replacement = retuneIfNeeded(batch, projectedTimingHistory);
        projectedTimingHistory = timingHistoryAfter(projectedTimingHistory, replacement.shots);
        return replacement;
      });
    };
    const ballTimeoutMs = batch => Math.max(5000, Math.ceil((batch.encodedSeconds + 3) * 1000));
    const playbackStillRequested = () => playbackRunning && token === playbackToken;

    try {
      if (infinite) {
        let currentBatch = takeNextBatch();
        if (!currentBatch) throw new Error("The drill produced no playable shots.");
        if (currentBatch.hostDelayBefore > 0) {
          await waitWithStatus(currentBatch.hostDelayBefore, token, "Long requested delay");
          if (!playbackRunning || token !== playbackToken) return;
        }
        currentBatch = retuneIfNeeded(currentBatch);
        const firstRecord = currentBatch.shots[0].record;
        const startPacket = Protocol.buildStartPacket([firstRecord], { mode: 3, value: 0, sequence: 0 });
        const firstPause = currentBatch.shots[0].encodedDelay;
        showActiveBatch(currentBatch, "checking Nova Ready…");
        let ballBaseline = robot.ballCounter;
        const startRequestedAt = performance.now();
        analysisLog("shot-command-requested", {
          transport:"nova-start", expectedShot:safeAnalysisValue(shotAnalysisExpectedShot),
          robotBallCounterBaseline:ballBaseline, firstPauseSeconds:firstPause,
        });
        const started = await robot.beginBatch(startPacket, {
          description: "endless one-slot stream",
          shouldStart: playbackStillRequested,
        });
        if (started == null || !playbackStillRequested()) return;
        analysisLog("shot-command-accepted", {
          transport:"nova-start", expectedShot:safeAnalysisValue(shotAnalysisExpectedShot),
          robotBallCounterBaseline:ballBaseline,
          commandRoundTripMs:Number((performance.now()-startRequestedAt).toFixed(3)), firstPauseSeconds:firstPause,
        });
        robot.log(`Ready check, heartbeat, and Start accepted in ${Math.round(performance.now() - startRequestedAt)} ms · first-ball pre-pause ${fmt(firstPause,2)} s`);
        showActiveBatch(currentBatch, `started · first ball in about ${fmt(firstPause,1)}s`);
        const liveContext = {
          token,
          currentBatch,
          timingHistory: timingHistorySnapshot(completedTimingHistory),
          expectedEndAt: performance.now() + currentBatch.encodedSeconds * 1000,
        };
        playbackLiveContext = liveContext;

        while (playbackRunning && token === playbackToken) {
          const ball = await robot.waitForBallEvent(ballBaseline, ballTimeoutMs(liveContext.currentBatch));
          ballBaseline = ball.counter;
          markBatchComplete(liveContext.currentBatch);
          if (!playbackRunning || token !== playbackToken) break;
          let candidate = takeNextBatch();
          if (!candidate) throw new Error("The infinite drill produced no next shot.");
          if (candidate.hostDelayBefore > 0) {
            robot.log("A delay longer than 2 seconds requires a controlled stream restart.", "warn");
            await robot.stopAndWaitFree();
            await waitWithStatus(candidate.hostDelayBefore, token, "Long requested delay");
            if (!playbackRunning || token !== playbackToken) break;
            candidate = retuneIfNeeded(candidate);
            const restart = Protocol.buildStartPacket([candidate.shots[0].record], { mode: 3, value: 0, sequence: 0 });
            ballBaseline = robot.ballCounter;
            const restarted = await robot.beginBatch(restart, {
              description: "continuous stream after long delay",
              shouldStart: playbackStillRequested,
            });
            if (restarted == null || !playbackStillRequested()) break;
          } else {
            candidate = await enqueuePlaybackUpdate(async () => {
              if (playbackLiveContext !== liveContext || !playbackRunning || token !== playbackToken) return null;
              const replacement = retuneIfNeeded(candidate);
              const requestedAt=performance.now();
              const expectedShot=analysisShotSnapshot(replacement.shots[0]);
              analysisLog("shot-command-requested", {transport:"nova-live-update",expectedShot:safeAnalysisValue(expectedShot),robotBallCounterBaseline:ballBaseline});
              await robot.updateActiveSequence(replacement.liveUpdatePacket, { description: "next streaming shot" });
              analysisLog("shot-command-accepted", {transport:"nova-live-update",expectedShot:safeAnalysisValue(expectedShot),robotBallCounterBaseline:ballBaseline,commandRoundTripMs:Number((performance.now()-requestedAt).toFixed(3))});
              liveContext.currentBatch = replacement;
              liveContext.timingHistory = timingHistorySnapshot(completedTimingHistory);
              liveContext.expectedEndAt = performance.now() + replacement.encodedSeconds * 1000;
              return replacement;
            });
            if (!candidate) break;
          }
          if (liveContext.currentBatch !== candidate) {
            liveContext.currentBatch = candidate;
            liveContext.timingHistory = timingHistorySnapshot(completedTimingHistory);
            liveContext.expectedEndAt = performance.now() + candidate.encodedSeconds * 1000;
          }
          showActiveBatch(candidate, "continuous stream");
        }
        if (playbackLiveContext === liveContext) playbackLiveContext = null;
      } else {
        let segment = takeFiniteSegment();
        while (segment && playbackRunning && token === playbackToken) {
          if (segment.hostDelayBefore > 0) {
            await waitWithStatus(segment.hostDelayBefore, token, "Long requested delay");
            if (!playbackRunning || token !== playbackToken) break;
          }
          segment.batches = retuneBatchSequence(segment.batches);
          segment.hostDelayBefore = segment.batches[0]?.hostDelayBefore || 0;
          let currentBatch = segment.batches[0];
          const startPacket = Protocol.buildStartPacket([currentBatch.shots[0].record], {
            mode: 1,
            value: segment.batches.length,
            sequence: 0,
          });
          const firstPause = currentBatch.shots[0].encodedDelay;
          showActiveBatch(currentBatch, "checking Nova Ready…");
          let ballBaseline = robot.ballCounter;
          const startRequestedAt = performance.now();
          analysisLog("shot-command-requested", {
            transport:"nova-start", expectedShot:safeAnalysisValue(shotAnalysisExpectedShot),
            robotBallCounterBaseline:ballBaseline, firstPauseSeconds:firstPause,
            queuedShotCount:segment.batches.length,
          });
          const started = await robot.beginBatch(startPacket, {
            description: `${segment.batches.length}-shot one-slot stream`,
            shouldStart: playbackStillRequested,
          });
          if (started == null || !playbackStillRequested()) break;
          analysisLog("shot-command-accepted", {
            transport:"nova-start", expectedShot:safeAnalysisValue(shotAnalysisExpectedShot),
            robotBallCounterBaseline:ballBaseline,
            commandRoundTripMs:Number((performance.now()-startRequestedAt).toFixed(3)), firstPauseSeconds:firstPause,
            queuedShotCount:segment.batches.length,
          });
          robot.log(`Ready check, heartbeat, and Start accepted in ${Math.round(performance.now() - startRequestedAt)} ms · first-ball pre-pause ${fmt(firstPause,2)} s`);
          showActiveBatch(currentBatch, `started · first ball in about ${fmt(firstPause,1)}s`);
          const liveContext = {
            token,
            currentBatch,
            timingHistory: timingHistorySnapshot(completedTimingHistory),
            expectedEndAt: performance.now() + currentBatch.encodedSeconds * 1000,
          };
          playbackLiveContext = liveContext;

          for (let index = 0; index < segment.batches.length && playbackRunning && token === playbackToken; index += 1) {
            const ball = await robot.waitForBallEvent(ballBaseline, ballTimeoutMs(liveContext.currentBatch));
            ballBaseline = ball.counter;
            markBatchComplete(liveContext.currentBatch);
            if (index + 1 >= segment.batches.length || !playbackRunning || token !== playbackToken) break;
            let candidate = segment.batches[index + 1];
            candidate = await enqueuePlaybackUpdate(async () => {
              if (playbackLiveContext !== liveContext || !playbackRunning || token !== playbackToken) return null;
              const replacement = retuneIfNeeded(candidate);
              const requestedAt=performance.now();
              const expectedShot=analysisShotSnapshot(replacement.shots[0]);
              analysisLog("shot-command-requested", {transport:"nova-live-update",expectedShot:safeAnalysisValue(expectedShot),robotBallCounterBaseline:ballBaseline});
              await robot.updateActiveSequence(replacement.liveUpdatePacket, { description: "next streaming shot" });
              analysisLog("shot-command-accepted", {transport:"nova-live-update",expectedShot:safeAnalysisValue(expectedShot),robotBallCounterBaseline:ballBaseline,commandRoundTripMs:Number((performance.now()-requestedAt).toFixed(3))});
              liveContext.currentBatch = replacement;
              liveContext.timingHistory = timingHistorySnapshot(completedTimingHistory);
              liveContext.expectedEndAt = performance.now() + replacement.encodedSeconds * 1000;
              return replacement;
            });
            if (!candidate) break;
            segment.batches[index + 1] = candidate;
            showActiveBatch(candidate, "continuous stream");
          }
          if (playbackLiveContext === liveContext) playbackLiveContext = null;
          if (!playbackRunning || token !== playbackToken) break;
          await robot.waitForFree(10000);
          segment = takeFiniteSegment();
        }
      }

      if (playbackRunning && token === playbackToken) {
        els.runStatus.textContent = `Stopped after ${completed} loops`;
      }
    } catch (error) {
      analysisLog("playback-error", { message:error.message });
      if (recording && !recording.endReason) {
        recording.endReason = "playback-error";
        recording.manifest.error ||= error.message;
      }
      if (options.purpose === "balanced-dataset" && !shotDatasetRequestedFinishReason) shotDatasetRequestedFinishReason = "playback-error";
      if (token === playbackToken && playbackRunning) {
        els.runStatus.textContent = `Stopped: ${error.message}`;
        toast(error.message);
        if (robot.connected && robotIsActive()) await robot.stopAndWaitFree().catch(stopError => robot.log(`Emergency cleanup Stop was not confirmed: ${stopError.message}`, "error"));
      }
    } finally {
      if (token === playbackToken) {
        playbackRunning = false;
        analysisLog("playback-finished", { token });
        liveRetunePending = false;
        if (liveRetuneTimer) clearTimeout(liveRetuneTimer);
        liveRetuneTimer = null;
        playbackLiveContext = null;
        activeNodeRef = null;
        activeEdgeRef = null;
        updatePlayButton();
        renderGraph();
        if (robot?.connected) noteRobotUse();
      }
      if (typeof options.onFinished === "function") {
        try { await options.onFinished(); }
        catch (error) { analysisLog("playback-finish-callback-error", { message:error.message }); }
      }
      if (recording) {
        if (stopPromise) await stopPromise;
        await finishDrillRecording(recording, recording.endReason || "completed");
      }
    }
  }
  async function waitWithStatus(seconds, token, prefix) {
    const duration = Math.max(0, finite(seconds, 0));
    if (duration <= 0) return;
    const start = performance.now();
    while (playbackRunning && token === playbackToken) {
      const elapsed = (performance.now() - start) / 1000;
      const remaining = duration - elapsed;
      if (remaining <= 0) return;
      els.runStatus.textContent = `${prefix} ${fmt(remaining,1)}s`;
      await sleep(Math.min(100, remaining * 1000), token);
    }
  }

  function sleep(ms, token) {
    return new Promise(resolve => setTimeout(() => resolve(token === playbackToken), ms));
  }

  async function stopPlayback() {
    if (stopPromise) return stopPromise;
    const recording = playbackRunning ? drillRecordingRun : null;
    if (drillRecordingRun && drillRecordingRun.status !== "finalizing") {
      drillRecordingRun.stopRequested = true;
      if (playbackRunning) drillRecordingRun.endReason ||= "stopped";
    }
    const hadCalibrationTest = calibrationTestRunning;
    const needsRobotStop = Boolean(robot?.connected && robot.authenticated && robot.wireState !== 3 && robot.wireState !== 0 && robot.wireState != null);
    if (!playbackRunning && !calibrationTestRunning && !needsRobotStop) return;
    analysisLog("playback-request", { action:"stop", needsRobotStop });

    playbackRunning = false;
    liveRetunePending = false;
    if (liveRetuneTimer) clearTimeout(liveRetuneTimer);
    liveRetuneTimer = null;
    playbackLiveContext = null;
    calibrationTestRunning = false;
    if (hadCalibrationTest) calibrationTestMessage = needsRobotStop ? "Stopping calibration test shot…" : "Calibration test shot canceled.";
    playbackToken += 1;
    activeNodeRef = null;
    activeEdgeRef = null;
    els.runStatus.textContent = needsRobotStop ? "Stopping Nova…" : "Stopped";
    updatePlayButton();
    renderGraph();

    stopPromise = (async () => {
      if (needsRobotStop) {
        try {
          await robot.stopAndWaitFree();
          els.runStatus.textContent = "Stopped · Nova Ready";
        } catch (error) {
          if (recording) {
            recording.endReason = "robot-stop-unconfirmed";
            recording.manifest.error ||= error.message;
          }
          els.runStatus.textContent = `Stop not confirmed: ${error.message}`;
          toast("Nova did not confirm Ready after Stop. Keep the physical power switch accessible.");
          robot.log(`Stop not confirmed: ${error.message}`, "error");
        }
      }
    })();

    try {
      await stopPromise;
    } finally {
      stopPromise = null;
      updatePlayButton();
      updateRobotUI();
      renderCalibrationTestShotPanel();
      if (robot?.connected) noteRobotUse();
    }
    if (recording) await finishDrillRecording(recording, recording.endReason || "stopped");
  }

  function updatePlayButton() {
    const active = playbackRunning || calibrationTestRunning || calibrationFeedRunning || robotIsActive() || drillRecordingFixture === "locked";
    const stopping = robot?.phase === "stopping";
    const preparing = drillRecordingRun?.status === "preparing";
    const finalizing = drillRecordingRun?.status === "finalizing";
    els.playBtn.classList.toggle("running", active || stopping || preparing);
    els.playIcon.textContent = active || stopping || preparing ? "■" : "▶";
    els.playText.textContent = stopping ? "Stopping…" : finalizing ? "Saving…" : active || preparing ? "Stop" : "Play";
    els.playBtn.disabled = finalizing;
    $("playOnceBtn").disabled = active || stopping || Boolean(drillRecordingRun);
    renderDrillRecording();
    renderShotAnalysisControls();
  }

  function updateProgress(completed, total, infinite, text) {
    els.runStatus.textContent = text;
  }

  function weightedChoice(edges) {
    if (!edges.length) return null;
    const total = edges.reduce((sum, edge) => sum + Math.max(0, edge.weight), 0);
    let value = Math.random() * total;
    for (const edge of edges) {
      value -= Math.max(0, edge.weight);
      if (value <= 0) return edge;
    }
    return edges.at(-1);
  }

  function generateTrace() {
    const drill = activeDrill();
    if (!drill) return;
    const limit = Math.round(clamp(els.previewLimitInput.value, 1, 1000, 80));
    const context = { events: [], transitions: 0 };
    const result = simulateDrill(drill.id, context, [], limit);
    els.previewList.replaceChildren();
    for (const event of context.events) {
      const li = document.createElement("li");
      li.textContent = event.title;
      const detail = document.createElement("span");
      detail.textContent = event.detail;
      li.appendChild(detail);
      els.previewList.appendChild(li);
    }
    els.previewStats.replaceChildren();
    for (const value of [
      `${context.events.filter(e => e.kind === "shot" || e.kind === "serve").length} balls`,
      `${context.events.filter(e => e.kind === "serve").length} serves`,
      `${context.events.filter(e => e.kind === "random").length} random choices`,
      `${context.events.filter(e => e.kind === "subdrill").length} sub-drill calls`,
    ]) {
      const chip = document.createElement("span");
      chip.className = "preview-stat";
      chip.textContent = value;
      els.previewStats.appendChild(chip);
    }
    els.previewStopReason.textContent = result.reason;
  }

  function simulateDrill(drillId, context, stack, limit) {
    if (stack.includes(drillId)) return { ok: false, reason: "Stopped: recursive sub-drill call." };
    const drill = getDrill(drillId);
    if (!drill) return { ok: false, reason: "Stopped: missing drill." };
    let node = getNode(drill, drill.startNodeId);
    const nextStack = [...stack, drillId];
    const repeaters = new Map(
      drill.nodes.filter(candidate => candidate.type === "counter").map(repeater => [repeater.id, repeater.startCount])
    );

    while (node && context.events.length < limit) {
      resetRepeatersTriggeredBySimulation(drill, node, context, repeaters);
      let edge = null;
      if (isBallNode(node)) {
        const adjusted = adjustedShotForRuntime(node.params, drillId, node.type);
        const p = adjusted.params;
        const suffix = adjusted.changed ? ` · live tuning · elev ${signed(p.elevationDeg,1)}°` : "";
        context.events.push({ kind: node.type, title: node.label, detail: `${fmt(p.speedMps,1)} m/s · ${spinWords(p.spinRps)}${suffix}` });
        edge = outgoing(drill, node.id)[0] ?? null;
      } else if (node.type === "random") {
        edge = weightedChoice(outgoing(drill, node.id));
        context.events.push({ kind: "random", title: node.label, detail: edge ? `Selected ${getNode(drill, edge.target)?.label}` : "No branch; set ends" });
      } else if (node.type === "drill") {
        context.events.push({ kind: "subdrill", title: node.label, detail: `Run ${getDrill(node.referencedDrillId)?.name || "missing drill"}` });
        const nested = simulateDrill(node.referencedDrillId, context, nextStack, limit);
        if (!nested.ok) return nested;
        edge = outgoing(drill, node.id)[0] ?? null;
      } else {
        const remaining = repeaters.get(node.id) ?? node.startCount;
        if (remaining > 0) {
          repeaters.set(node.id, remaining - 1);
          edge = edgeForSlot(drill, node.id, "A");
          context.events.push({ kind: "counter", title: node.label, detail: `Repeat; ${remaining - 1} remaining` });
        } else {
          repeaters.set(node.id, node.startCount);
          edge = edgeForSlot(drill, node.id, "B");
          context.events.push({ kind: "counter", title: node.label, detail: `Finish; reset to ${node.startCount}` });
        }
      }
      if (!edge) return { ok: true, reason: `Set ended after “${node.label}”.` };
      if (inheritsRepeaterTiming(node, edge)) {
        node = getNode(drill, edge.target);
        continue;
      }
      if (edge.timingMode === "adaptive") {
        const target = getNode(drill, edge.target);
        context.events.push({ kind: "delay", title: edgeTimingLabel(drill, edge), detail: `Adaptive before ${isBallNode(target) ? target.label : "the next ball"} · exact delay is computed from the sampled balls` });
      } else {
        const effectiveDelay = tunedDelaySeconds(edge.delaySeconds);
        if (effectiveDelay > 0) {
          const tunedNote = Math.abs(effectiveDelay - edge.delaySeconds) > 1e-6 ? ` · stored ${fmt(edge.delaySeconds,2)} s` : "";
          context.events.push({ kind: "delay", title: `M: ${fmt(effectiveDelay,2)}s`, detail: `Before ${getNode(drill, edge.target)?.label || "next node"}${tunedNote}` });
        }
      }
      node = getNode(drill, edge.target);
    }
    return context.events.length >= limit ? { ok: false, reason: `Stopped at the ${limit}-event preview limit.` } : { ok: true, reason: "Set ended." };
  }

  function resetRepeatersTriggeredBySimulation(drill, triggered, context, repeaters) {
    for (const repeater of drill.nodes.filter(node => node.type === "counter" && node.clearOnNodeIds.includes(triggered.id))) {
      repeaters.set(repeater.id, repeater.startCount);
      context.events.push({ kind: "reset", title: `${repeater.label} reset`, detail: `Triggered by ${triggered.label}` });
    }
  }

  function fitGraph() {
    const drill = activeDrill();
    const endpoints = syntheticEndpointPositions(drill || { nodes: [] });
    if (!drill?.nodes.length) {
      applyGraphZoom(1);
      els.graphViewport.scrollTo({ left: 0, top: 0, behavior: "auto" });
      return;
    }

    // The graph is deliberately a readable vertical document rather than a miniature
    // overview. Keep cards near native size and let the canvas scroll/pan.
    // The Fit button still gives users an explicit overview when they want one.
    applyGraphZoom(.86);
    const startX = Math.max(0, endpoints.start.x * graphZoom - els.graphViewport.clientWidth / 2 + 55 * graphZoom);
    const startY = Math.max(0, (endpoints.start.y - 24) * graphZoom);
    els.graphViewport.scrollTo({ left: startX, top: startY, behavior: "smooth" });
  }

  function cloneDrillForUser(source, { folderId = null, nameBase = null } = {}) {
    const clone = structuredClone(source);
    const idMap = new Map();
    clone.id = makeId("drill");
    clone.name = uniqueDrillName(nameBase || `${builtInDisplayName(source.name)} copy`);
    clone.folderId = library.folders.some(folder => folder.id === folderId) ? folderId : null;
    delete clone.builtIn;
    delete clone.libraryFolderId;
    delete clone.training;
    clone.nodes.forEach(node => {
      const old = node.id;
      node.id = makeId(node.type);
      idMap.set(old, node.id);
    });
    clone.edges.forEach(edge => {
      edge.id = makeId("edge");
      edge.source = idMap.get(edge.source);
      edge.target = idMap.get(edge.target);
    });
    clone.nodes.filter(node => node.type === "counter").forEach(node => {
      node.clearOnNodeIds = node.clearOnNodeIds.map(id => idMap.get(id)).filter(Boolean);
    });
    clone.startNodeId = idMap.get(source.startNodeId) ?? clone.nodes[0]?.id ?? null;
    return clone;
  }

  function variationShiftedToEffectiveShot(variation, baseParams, adjustment) {
    if (!variation?.enabled) return null;
    const copy = structuredClone(variation);
    const speedDelta = adjustment.params.speedMps - baseParams.speedMps;
    const spinDelta = adjustment.params.spinRps - baseParams.spinRps;
    const elevationDelta = adjustment.params.elevationDeg - baseParams.elevationDeg;
    const aimDelta = adjustment.params.aimDeg - baseParams.aimDeg;
    const clearanceDeltaCm = ((adjustment.prediction?.net?.clearanceM ?? 0) - (adjustment.basePrediction?.net?.clearanceM ?? 0)) * 100;
    copy.speed.minMps += speedDelta; copy.speed.maxMps += speedDelta;
    copy.spin.minRps += spinDelta; copy.spin.maxRps += spinDelta;
    if (copy.launch) {
      copy.launch.minElevationDeg += elevationDelta; copy.launch.maxElevationDeg += elevationDelta;
      copy.launch.minAimDeg += aimDelta; copy.launch.maxAimDeg += aimDelta;
    }
    copy.clearance.minCm += clearanceDeltaCm; copy.clearance.maxCm += clearanceDeltaCm;
    return ShotVariation.normalizeVariation(copy, adjustment.params, adjustment.prediction?.net?.clearanceM);
  }

  function saveEffectiveDrillAsNew() {
    if (playbackRunning || calibrationTestRunning || robotIsActive()) { toast("Stop the robot before saving the current effective drill."); return; }
    const source = activeDrill();
    if (!source) return;
    let compiled;
    try { compiled = compileRobotSet(source.id); }
    catch (error) { toast(error instanceof Error ? error.message : String(error)); return; }
    if (!compiled.shots.length) { toast("This drill has no playable sequence to save."); return; }
    const effective = [];
    for (const shot of compiled.shots) {
      const adjustment = adjustedShotForRuntime(shot.params, shot.drillId, shot.nodeType);
      if (!adjustment.feasible) {
        toast(`Cannot save: “${shot.label}” is not feasible from the current position and adjustments.`);
        return;
      }
      effective.push({ shot, adjustment });
    }
    const saved = defaultDrill(uniqueDrillName(`${isActiveBuiltIn() ? builtInDisplayName(source.name) : source.name} — current setup`));
    saved.description = `Saved runtime result of “${isActiveBuiltIn() ? builtInDisplayName(source.name) : source.name}”. Robot position and live adjustments were baked into this sampled sequence; the source drill was not changed.`;
    saved.tags = [...new Set([...(source.tags || []), "saved setup"])];
    saved.robotPose = { ...currentRobotPose() };
    saved.settings = {
      repetitions: source.settings.repetitions,
      delayBetweenSets: tunedDelaySeconds(source.settings.delayBetweenSets),
    };
    saved.nodes = effective.map(({ shot, adjustment }, index) => ({
      id: makeId(shot.nodeType || "shot"), type: shot.nodeType || "shot", label: shot.label,
      x: 150 + (index % 4) * 320, y: 220 + Math.floor(index / 4) * 230,
      params: { ...adjustment.params },
      variation: variationShiftedToEffectiveShot(shot.variation, shot.params, adjustment),
    }));
    saved.startNodeId = saved.nodes[0]?.id || null;
    saved.nodes.slice(0, -1).forEach((node, index) => saved.edges.push({
      id: makeId("edge"), source: node.id, sourceSlot: "next", target: saved.nodes[index + 1].id,
      weight: 1, delaySeconds: tunedDelaySeconds(effective[index + 1].shot.delayBefore), timingMode: "manual", autoSpeedPct: 100,
    }));
    library.drills.push(saved);
    library.activeDrillSource = "user";
    library.activeDrillId = saved.id;
    liveTuning = { ...DrillAdjustments.DEFAULT_TUNING };
    liveTuningCache.clear();
    saveLiveTuningPreference();
    saveLibrary(); renderAll(); renderLiveTuning();
    toast(`Saved and selected “${saved.name}”. Live tuning was reset because its result is now stored in the new drill.`);
  }

  function createDrill() {
    if (libraryView.root !== "user") selectLibraryRoot("user");
    const drill = defaultDrill(uniqueDrillName("New drill"));
    drill.folderId = libraryView.folderId || null;
    library.drills.push(drill);
    library.activeDrillSource = "user";
    library.activeDrillId = drill.id;
    selection = null;
    commit({ message: "New drill created" });
    navigateApp("editor", { push: true });
    setTimeout(() => {
      fitGraph();
      openAddNodeMenu();
    }, 30);
  }

  function copyActiveBuiltInToMyDrills() {
    const source = activeDrill();
    if (!source || !isActiveBuiltIn()) return;
    const clone = cloneDrillForUser(source, { folderId: null, nameBase: `${builtInDisplayName(source.name)} copy` });
    library.drills.push(clone);
    library.activeDrillSource = "user";
    library.activeDrillId = clone.id;
    libraryView = { section: "browser", root: "user", folderId: clone.folderId, query: "", trainingPathId: null };
    els.librarySearchInput.value = "";
    selection = null;
    commit({ message: "Copied to My drills" });
    setTimeout(fitGraph, 30);
  }

  function duplicateActiveDrill() {
    const source = activeDrill();
    if (!source) return;
    if (isActiveBuiltIn()) { copyActiveBuiltInToMyDrills(); return; }
    const clone = cloneDrillForUser(source, { folderId: source.folderId || null, nameBase: `${source.name} copy` });
    library.drills.push(clone);
    library.activeDrillSource = "user";
    library.activeDrillId = clone.id;
    libraryView = { section: "browser", root: "user", folderId: clone.folderId || null, query: "", trainingPathId: null };
    selection = null;
    commit({ message: "Drill duplicated" });
  }

  function deleteActiveDrill() {
    const drill = activeDrill();
    if (!drill) return;
    if (isActiveBuiltIn()) { toast("Built-in presets cannot be deleted."); return; }
    askConfirm("Delete drill?", `Delete “${drill.name}”? Sub-drill nodes that reference it will become invalid.`, () => {
      library.drills = library.drills.filter(d => d.id !== drill.id);
      const next = library.drills.find(d => (d.folderId || null) === (drill.folderId || null)) || library.drills[0];
      if (next) {
        library.activeDrillSource = "user";
        library.activeDrillId = next.id;
      } else {
        library.activeDrillSource = "builtin";
        library.activeDrillId = builtInCatalog.defaultDrillId;
      }
      selection = null;
      commit({ message: "Drill deleted" });
    });
  }

  function uniqueFolderName(base, parentId, excludeId = null) {
    const clean = String(base || "New folder").trim().slice(0, 90) || "New folder";
    const used = new Set(library.folders
      .filter(folder => folder.id !== excludeId && (folder.parentId || null) === (parentId || null))
      .map(folder => folder.name.toLowerCase()));
    if (!used.has(clean.toLowerCase())) return clean;
    let index = 2;
    while (used.has(`${clean} ${index}`.toLowerCase())) index += 1;
    return `${clean} ${index}`;
  }

  function openFolderDialog(mode) {
    if (libraryView.root !== "user") return;
    const folder = folderById("user", libraryView.folderId);
    folderDialogMode = mode;
    els.folderDialogTitle.textContent = mode === "rename" ? "Rename folder" : "New folder";
    els.folderNameInput.value = mode === "rename" && folder ? folder.name : "";
    els.folderDialog.showModal();
    setTimeout(() => els.folderNameInput.focus(), 20);
  }

  function saveFolderDialog() {
    const parentFolder = folderById("user", libraryView.folderId);
    if (folderDialogMode === "rename" && parentFolder) {
      parentFolder.name = uniqueFolderName(els.folderNameInput.value, parentFolder.parentId, parentFolder.id);
      els.folderDialog.close();
      commit({ message: "Folder renamed" });
      return;
    }
    const parentId = parentFolder?.id || null;
    const folder = {
      id: makeId("folder"),
      name: uniqueFolderName(els.folderNameInput.value, parentId),
      parentId,
    };
    library.folders.push(folder);
    els.folderDialog.close();
    libraryView.folderId = folder.id;
    commit({ message: "Folder created" });
  }

  function deleteCurrentFolder() {
    const folder = folderById("user", libraryView.folderId);
    if (!folder) return;
    askConfirm(
      "Delete folder?",
      `Delete “${folder.name}”? Drills and subfolders inside it will be moved up one level; no drills will be deleted.`,
      () => {
        const parentId = folder.parentId || null;
        library.drills.forEach(drill => { if (drill.folderId === folder.id) drill.folderId = parentId; });
        library.folders.forEach(child => { if (child.parentId === folder.id) child.parentId = parentId; });
        library.folders = library.folders.filter(item => item.id !== folder.id);
        libraryView.folderId = parentId;
        commit({ message: "Folder removed; contents kept" });
      }
    );
  }

  function folderDepth(folder) {
    let depth = 0;
    let cursor = folder;
    const seen = new Set();
    while (cursor?.parentId && !seen.has(cursor.id)) {
      seen.add(cursor.id);
      depth += 1;
      cursor = folderById("user", cursor.parentId);
    }
    return depth;
  }

  function openMoveDrillDialog() {
    const drill = activeDrill();
    if (!drill || isActiveBuiltIn()) return;
    els.moveDrillFolderSelect.replaceChildren();
    const rootOption = document.createElement("option");
    rootOption.value = "";
    rootOption.textContent = "My drills /";
    els.moveDrillFolderSelect.appendChild(rootOption);
    for (const folder of [...library.folders].sort((a, b) => {
      const ap = folderPath("user", a.id).map(item => item.name).join("/");
      const bp = folderPath("user", b.id).map(item => item.name).join("/");
      return ap.localeCompare(bp);
    })) {
      const option = document.createElement("option");
      option.value = folder.id;
      option.textContent = `${"  ".repeat(folderDepth(folder) + 1)}${folder.name}`;
      if ((drill.folderId || "") === folder.id) option.selected = true;
      els.moveDrillFolderSelect.appendChild(option);
    }
    els.moveDrillDialog.showModal();
  }

  function moveActiveDrill() {
    const drill = activeDrill();
    if (!drill || isActiveBuiltIn()) return;
    const target = els.moveDrillFolderSelect.value || null;
    drill.folderId = library.folders.some(folder => folder.id === target) ? target : null;
    libraryView = { section: "browser", root: "user", folderId: drill.folderId || null, query: "", trainingPathId: null };
    els.moveDrillDialog.close();
    commit({ message: "Drill moved" });
  }

  function exportLibrary() {
    const blob = new Blob([JSON.stringify(library, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "table-tennis-robot-studio-my-drills.json";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    toast("My drills, player models and calibration exported");
  }

  function importLibrary(file) {
    const reader = new FileReader();
    reader.addEventListener("load", () => {
      try {
        library = sanitizeLibrary(JSON.parse(String(reader.result)));
        libraryView = { section: "browser", root: library.activeDrillSource === "user" ? "user" : "builtin", folderId: library.activeDrillSource === "user" ? (activeDrill()?.folderId || null) : (activeDrill()?.libraryFolderId || "builtin-root"), query: "", trainingPathId: null };
        selection = null;
        stopPlayback();
        commit({ message: "My drills, player models and calibration imported" });
        setTimeout(fitGraph, 40);
      } catch (error) {
        toast(error instanceof Error ? error.message : "Import failed.");
      }
    });
    reader.readAsText(file);
  }

  function askConfirm(title, text, callback, options = {}) {
    confirmCallback = callback;
    confirmCancelCallback = typeof options.onCancel === "function" ? options.onCancel : null;
    els.confirmTitle.textContent = title;
    els.confirmText.textContent = text;
    els.confirmActionBtn.textContent = options.actionLabel || "Confirm";
    els.confirmActionBtn.className = `button ${options.actionClass || "danger"}`;
    els.confirmDialog.showModal();
  }
  function toast(message) {
    clearTimeout(toastTimer);
    els.toast.textContent = message;
    els.toast.classList.add("visible");
    toastTimer = setTimeout(() => els.toast.classList.remove("visible"), 2700);
  }

  function fmt(value, digits = 2) {
    const n = Number(value);
    if (!Number.isFinite(n)) return "—";
    const fixed = n.toFixed(digits);
    return fixed.includes(".") ? fixed.replace(/0+$/, "").replace(/\.$/, "") : fixed;
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }
  function attr(value) { return escapeHtml(value); }

  function robotPhaseLabel(snapshot = robot?.snapshot()) {
    if (!snapshot) return "Controller unavailable";
    if (!snapshot.browserSupported && !snapshot.connected) return "Bluetooth unavailable";
    if (!snapshot.connected) {
      const pending = {
        "choosing-device": "Choose Nova…",
        "connecting": "Connecting…",
        "authenticating": "Authenticating…",
      }[snapshot.phase];
      return pending || "Disconnected";
    }
    if (snapshot.wireState != null) return snapshot.stateName;
    return {
      "authenticating": "Authenticating…",
      "initializing": "Initializing…",
      "connected-busy": "Connected",
    }[snapshot.phase] || "Connected";
  }

  function browserBluetoothInstructions() {
    if (!globalThis.isSecureContext) {
      return "Open Table Tennis Robot Studio over HTTPS (GitHub Pages is fine) or localhost. Web Bluetooth is blocked on ordinary http:// pages.";
    }
    const ua = navigator.userAgent || "";
    const ios = /iPhone|iPad|iPod/i.test(ua);
    const firefox = /Firefox|FxiOS/i.test(ua);
    const safari = /Safari/i.test(ua) && !/Chrome|Chromium|CriOS|Edg|OPR|Brave/i.test(ua);
    const brave = /Brave/i.test(ua) || Boolean(navigator.brave);
    if (ios) return "iPhone/iPad Safari and Chrome do not normally expose Web Bluetooth. The lowest-friction option is a Web-Bluetooth-capable iOS browser if one is available on your device, otherwise use Android Chrome/Brave or desktop Chrome/Edge.";
    if (firefox) return "Firefox does not expose Web Bluetooth. Open this site in Chrome, Chromium, Edge, or another Chromium browser, then press Connect Nova.";
    if (safari) return "Safari does not expose Web Bluetooth. Open this site in Chrome, Chromium, or Edge, then press Connect Nova.";
    if (brave) return "Brave needs Bluetooth permission for this site. Check Brave Settings → Site settings → Bluetooth devices (wording may vary), allow this site, reload, then press Connect Nova. If the Bluetooth permission is not available, try Chrome.";
    return "This Chromium browser is not exposing Web Bluetooth. Make sure Bluetooth is enabled, this site is allowed to use Bluetooth devices, and the page is HTTPS. Reload after changing the permission. Chrome or Edge usually works without an experimental flag.";
  }

  function requestRobotConnection(reason, continuation = null) {
    if (robot?.connected && robot.authenticated) {
      if (typeof continuation === "function") void continuation();
      return true;
    }
    pendingRobotReason = String(reason || "This action");
    pendingRobotAction = typeof continuation === "function" ? continuation : null;
    if (els.robotDialogContext) {
      els.robotDialogContext.hidden = false;
      els.robotDialogContext.textContent = robotConnectAttempt
        ? `Connecting to Nova for ${pendingRobotReason.toLowerCase()}…`
        : `Looking for a nearby Nova for ${pendingRobotReason.toLowerCase()}…`;
    }
    updateRobotUI();
    if (!robotConnectAttempt) {
      // Native Android connects a single nearby Nova automatically and asks
      // for a choice when several are found. Browsers open their BLE picker.
      robotConnectAttempt = robot.connect().then(async () => {
        if (!robot.connected || !robot.authenticated) throw new Error("Nova did not finish connecting.");
        armRobotIdleStop();
        noteRobotUse();
        const continuation = pendingRobotAction;
        clearPendingRobotAction();
        if (els.robotDialog.open) els.robotDialog.close();
        if (continuation) await continuation();
      }).catch(error => {
        const message = error instanceof Error ? error.message : String(error);
        if (els.robotDialogContext) {
          els.robotDialogContext.hidden = false;
          els.robotDialogContext.textContent = `${pendingRobotReason || "This action"} needs a Nova connection. ${message} You can try Connect Nova manually.`;
        }
        updateRobotUI();
        if (!els.robotDialog.open) els.robotDialog.showModal();
      }).finally(() => { robotConnectAttempt = null; });
    }
    return false;
  }

  function clearPendingRobotAction() {
    pendingRobotAction = null;
    pendingRobotReason = "";
    if (els.robotDialogContext) {
      els.robotDialogContext.hidden = true;
      els.robotDialogContext.textContent = "";
    }
  }

  function renderRobotIdleSettings() {
    if (!els.robotIdleStopInput || !els.robotIdleStopStatus || !els.robotIdleDisconnectInput || !els.robotIdleStatus || !library) return;
    const stopMinutes = library.robotSettings.stopAfterNoShotMinutes;
    const disconnectMinutes = library.robotSettings.disconnectAfterIdleMinutes;
    els.robotIdleStopInput.value = String(stopMinutes);
    els.robotIdleDisconnectInput.value = String(disconnectMinutes);
    if (!robot?.connected) {
      els.robotIdleStopStatus.textContent = stopMinutes ? `STOP will be sent after ${stopMinutes} minute${stopMinutes === 1 ? "" : "s"} without a shot.` : "Automatic STOP is off.";
    } else if (!stopMinutes) {
      els.robotIdleStopStatus.textContent = "Connected · automatic STOP is off.";
    } else if (robotIdleStopping) {
      els.robotIdleStopStatus.textContent = "Sending STOP and confirming Nova state…";
    } else if (robotIdleStopIssued) {
      els.robotIdleStopStatus.textContent = "STOP confirmed · BLE remains connected.";
    } else {
      const remainingMs = Math.max(0, robotLastShotAt + stopMinutes * 60000 - Date.now());
      els.robotIdleStopStatus.textContent = `Connected · STOP in about ${Math.max(1, Math.ceil(remainingMs / 60000))} minute${remainingMs > 60000 ? "s" : ""} if no ball is served.`;
    }
    if (!robot?.connected) {
      els.robotIdleStatus.textContent = disconnectMinutes ? `BLE will disconnect after ${disconnectMinutes} minutes without robot use.` : "Automatic BLE disconnect is off.";
    } else if (!disconnectMinutes) {
      els.robotIdleStatus.textContent = "Connected · automatic disconnect is off.";
    } else if (robotIdleDisconnecting) {
      els.robotIdleStatus.textContent = "Stopping safely and disconnecting…";
    } else {
      const remainingMs = Math.max(0, robotLastUseAt + disconnectMinutes * 60000 - Date.now());
      els.robotIdleStatus.textContent = `Connected · disconnects after about ${Math.max(1, Math.ceil(remainingMs / 60000))} minute${remainingMs > 60000 ? "s" : ""} without robot use.`;
    }
  }

  function renderPlayerModelSettings() {
    if (!els.playerModelSelect || !library) return;
    const model = activePlayerModel();
    els.playerModelSelect.innerHTML = library.playerModels
      .map(item => `<option value="${attr(item.id)}"${item.id === model.id ? " selected" : ""}>${escapeHtml(item.name)}</option>`)
      .join("");
    els.playerModelName.value = model.name;
    els.playerTimingSpeed.value = String(model.timingSpeedPct);
    els.playerTimingSpeedOutput.textContent = `${fmt(model.timingSpeedPct, 0)}%`;
    document.querySelectorAll("[data-player-model-field]").forEach(input => {
      input.value = String(model[input.dataset.playerModelField]);
    });
    els.deletePlayerModelBtn.disabled = library.playerModels.length <= 1;
  }

  function updateActivePlayerModel(patch) {
    const index = library.playerModels.findIndex(model => model.id === library.activePlayerModelId);
    if (index < 0) return;
    library.playerModels[index] = AdaptiveTiming.normalizePlayerModel({ ...library.playerModels[index], ...patch }, library.playerModels[index].id);
    saveLibrary();
    renderPlayerModelSettings();
    renderGraph();
  }

  function clearRobotIdleTimer() {
    if (robotIdleTimer) clearTimeout(robotIdleTimer);
    robotIdleTimer = null;
  }

  function clearRobotIdleStopTimer() {
    if (robotIdleStopTimer) clearTimeout(robotIdleStopTimer);
    robotIdleStopTimer = null;
  }

  function scheduleRobotIdleStop() {
    clearRobotIdleStopTimer();
    renderRobotIdleSettings();
    const minutes = library?.robotSettings?.stopAfterNoShotMinutes || 0;
    if (!robot?.connected || !minutes || robotIdleStopping || robotIdleStopIssued) return;
    const remainingMs = Math.max(250, robotLastShotAt + minutes * 60000 - Date.now());
    robotIdleStopTimer = setTimeout(() => { void stopRobotAfterShotIdle(); }, remainingMs);
  }

  function armRobotIdleStop() {
    robotLastShotAt = Date.now();
    robotIdleStopIssued = false;
    scheduleRobotIdleStop();
  }

  function noteRobotShot(event) {
    armRobotIdleStop();
    noteRobotUse();
    const raw = event?.detail || robot?.lastBallEvent || {};
    let datasetSample = null;
    if (shotDatasetCaptureRunning && shotAnalysisSession?.dataset?.schedule) {
      datasetSample = shotAnalysisSession.dataset.schedule[shotDatasetDelivered] || null;
      if (datasetSample) {
        shotDatasetDelivered += 1;
        shotAnalysisSession.dataset.completedSamples = shotDatasetDelivered;
      }
    }
    analysisLog("robot-ball-event", {
      raw:safeAnalysisValue(raw),
      expectedShot:safeAnalysisValue(shotAnalysisExpectedShot),
      datasetSample:safeAnalysisValue(datasetSample),
      deliveredIndex:datasetSample ? shotDatasetDelivered : null,
    });
    renderShotDatasetControls();
  }

  async function stopRobotAfterShotIdle() {
    if (!robot?.connected || robotIdleStopping || robotIdleStopIssued) return;
    robotIdleStopping = true;
    clearRobotIdleStopTimer();
    renderRobotIdleSettings();
    try {
      if (calibrationFeedRunning) await stopGuidedFeed();
      if (playbackRunning || calibrationTestRunning || robotIsActive()) await stopPlayback();
      await robot.stopForIdle();
      robotIdleStopIssued = true;
      toast("Nova STOP confirmed · Bluetooth remains connected");
    } catch (error) {
      robot.log(`Automatic idle STOP was not confirmed: ${error.message}`, "error");
      toast(`Nova STOP was not confirmed: ${error.message}`);
    } finally {
      robotIdleStopping = false;
      updateRobotUI();
    }
  }

  function scheduleRobotIdleDisconnect() {
    clearRobotIdleTimer();
    renderRobotIdleSettings();
    const minutes = library?.robotSettings?.disconnectAfterIdleMinutes || 0;
    if (!robot?.connected || !minutes || robotIdleDisconnecting) return;
    const remainingMs = Math.max(250, robotLastUseAt + minutes * 60000 - Date.now());
    robotIdleTimer = setTimeout(() => { void disconnectRobotAfterIdle(); }, remainingMs);
  }

  function noteRobotUse() {
    robotLastUseAt = Date.now();
    scheduleRobotIdleDisconnect();
  }

  async function enterRobotIdleState(reason = "Robot idle") {
    if (!robot?.connected) return;
    if (calibrationFeedRunning) await stopGuidedFeed();
    if (playbackRunning || calibrationTestRunning || robotIsActive()) await stopPlayback();
    if (robot.connected && robot.authenticated && robot.wireState !== 3 && robot.wireState !== 0) {
      await robot.stopAndWaitFree();
    }
    robot.log(`${reason}: Nova Ready; connection retained`, "info");
    noteRobotUse();
  }

  async function disconnectRobotAfterIdle() {
    if (!robot?.connected || robotIdleDisconnecting) return;
    if (playbackRunning || calibrationTestRunning || calibrationFeedRunning || robotIsActive()) {
      noteRobotUse();
      return;
    }
    robotIdleDisconnecting = true;
    clearRobotIdleTimer();
    renderRobotIdleSettings();
    try {
      await enterRobotIdleState("Connection timeout");
      if (!robotIdleStopIssued) {
        await robot.stopForIdle();
        robotIdleStopIssued = true;
      }
      await robot.disconnect({ stopFirst: true });
      toast("Nova safely stopped and disconnected after inactivity");
    } catch (error) {
      robot.log(`Inactivity shutdown was not confirmed: ${error.message}`, "error");
      toast(`Nova inactivity shutdown was not confirmed: ${error.message}`);
    } finally {
      robotIdleDisconnecting = false;
      updateRobotUI();
    }
  }

  function updateRobotUI() {
    const snapshot = robot?.snapshot() || {
      connected: false,
      ready: false,
      authenticated: false,
      browserSupported: false,
      phase: "unavailable",
      serial: "",
      deviceName: "",
      deviceId: "",
      wireState: null,
      stateDetail: 0,
      stateName: "Unknown",
    };
    const label = robotPhaseLabel(snapshot);
    const connecting = ["choosing-device", "connecting", "authenticating"].includes(snapshot.phase);

    els.robotConnectBtn.textContent = snapshot.connected ? "Disconnect Nova" : connecting ? "Connecting…" : "Connect Nova";
    els.robotConnectBtn.disabled = connecting;
    els.robotStatusText.textContent = "Nova";
    els.robotStatusBtn.title = label;
    els.robotStatusBtn.className = "global-robot-status";
    const statusClass = !snapshot.connected ? (snapshot.browserSupported ? "disconnected" : "unsupported")
      : snapshot.ready ? "ready"
      : [4, 6].includes(snapshot.wireState) ? "running"
      : [2, 5, 7].includes(snapshot.wireState) ? "busy"
      : snapshot.wireState === 202 ? "error" : "connected";
    els.robotStatusBtn.classList.add(statusClass);
    [els.robotPageDot].filter(Boolean).forEach(dot => { dot.className = `status-dot ${snapshot.connected ? "connected" : "disconnected"}`; });
    if (els.robotPageConnection) els.robotPageConnection.textContent = snapshot.connected ? `Nova ${label}` : "Nova disconnected";
    if (els.robotPageDevice) els.robotPageDevice.textContent = snapshot.connected
      ? (snapshot.deviceName || snapshot.serial || "Connected")
      : snapshot.transport === "native-android" ? "Native Android Bluetooth available"
      : snapshot.browserSupported ? "Web Bluetooth available" : "Web Bluetooth unavailable";

    els.robotDialogConnection.textContent = snapshot.connected
      ? `${snapshot.authenticated ? "Authenticated" : "Connected"} · ${label}`
      : label;
    els.robotDialogDevice.textContent = snapshot.deviceName || snapshot.deviceId || "—";
    els.robotDialogSerial.textContent = snapshot.serial || "—";
    els.robotDialogState.textContent = snapshot.wireState == null
      ? "—"
      : `${snapshot.wireState} · ${snapshot.stateName}${snapshot.stateDetail ? ` · detail ${snapshot.stateDetail}` : ""}`;
    els.robotRefreshStatusBtn.disabled = !snapshot.connected || !snapshot.authenticated;
    els.robotDisconnectBtn.disabled = !snapshot.connected;

    if (snapshot.transport === "native-android") {
      els.robotBrowserNotice.className = "robot-browser-notice ok";
      els.robotBrowserNotice.textContent = snapshot.connected
        ? "Native Android BLE session active. Heartbeat runs every 10 seconds while connected."
        : "Native Android Bluetooth is ready. Press Connect Nova and choose the robot found nearby.";
    } else if (!globalThis.isSecureContext || !navigator.bluetooth) {
      els.robotBrowserNotice.className = "robot-browser-notice error";
      els.robotBrowserNotice.textContent = browserBluetoothInstructions();
    } else {
      els.robotBrowserNotice.className = "robot-browser-notice ok";
      els.robotBrowserNotice.textContent = snapshot.connected
        ? "Direct BLE session active. Heartbeat runs every 10 seconds while connected."
        : "Web Bluetooth is ready. Press Connect Nova and choose your robot in the browser device picker.";
    }
    if (els.robotDialogConnectBtn) {
      els.robotDialogConnectBtn.hidden = snapshot.connected;
      els.robotDialogConnectBtn.disabled = connecting || (!snapshot.browserSupported && !snapshot.connected);
      els.robotDialogConnectBtn.textContent = connecting ? "Connecting…" : "Connect Nova";
    }
    if (!snapshot.connected) clearRobotIdleTimer();
    else if (!robotIdleTimer && !robotIdleDisconnecting) scheduleRobotIdleDisconnect();
    if (!snapshot.connected) {
      clearRobotIdleStopTimer();
      robotIdleStopIssued = false;
    } else if (!robotIdleStopTimer && !robotIdleStopping && !robotIdleStopIssued) {
      scheduleRobotIdleStop();
    }
    renderRobotIdleSettings();
    updatePlayButton();
    renderCalibrationTestShotPanel();
    renderGuidedCalibration();
  }

  function downloadTextFile(filename, text, type = "text/plain") {
    const blob = new Blob([String(text || "")], { type });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  }

  function appendRobotLog(detail) {
    const time = detail.time instanceof Date ? detail.time : new Date(detail.time || Date.now());
    const stamp = time.toLocaleTimeString([], { hour12: false });
    const marker = detail.direction === "tx" ? "TX" : detail.direction === "rx" ? "RX" : detail.direction === "error" ? "!!" : detail.direction === "warn" ? "! " : "· ";
    const line = `${stamp} ${marker} ${detail.message}${detail.hex ? `\n    ${detail.hex}` : ""}`;
    robotLogLines.push(line);
    if (robotLogLines.length > 120) robotLogLines = robotLogLines.slice(-120);
    els.robotLog.textContent = robotLogLines.join("\n");
    els.robotLog.scrollTop = els.robotLog.scrollHeight;
    analysisLog("robot-log", detail);
  }

  async function connectOrDisconnectRobot() {
    if (!robot) { toast("Robot controller module is unavailable."); return; }
    try {
      if (robot.connected) {
        clearPendingRobotAction();
        if (calibrationFeedRunning) await stopGuidedFeed();
        if (playbackRunning || calibrationTestRunning || robotIsActive()) await stopPlayback();
        if (!robotIdleStopIssued) await robot.stopForIdle();
        await robot.disconnect({ stopFirst: false });
        clearRobotIdleTimer();
        clearRobotIdleStopTimer();
        toast("Nova disconnected");
      } else {
        await robot.connect();
        armRobotIdleStop();
        noteRobotUse();
        const snapshot = robot.snapshot();
        toast(snapshot.ready ? `Connected to ${snapshot.deviceName || "Nova"} · Ready` : `Connected · ${snapshot.stateName}`);
        const continuation = pendingRobotAction;
        clearPendingRobotAction();
        if (els.robotDialog.open) els.robotDialog.close();
        if (continuation) await continuation();
      }
    } catch (error) {
      if (error?.name === "NotFoundError") toast("No Nova selected. You can press Connect Nova when you're ready.");
      else toast(error instanceof Error ? error.message : String(error));
      updateRobotUI();
    }
  }
  async function refreshRobotStatus() {
    if (!robot?.connected || !robot.authenticated) return;
    try {
      const status = await robot.queryStatus();
      noteRobotUse();
      toast(`Nova: ${status.name}`);
    } catch (error) {
      toast(error.message);
    }
  }

  async function disconnectRobotFromDialog() {
    if (!robot?.connected) return;
    try {
      if (playbackRunning || robotIsActive()) await stopPlayback();
      if (!robotIdleStopIssued) await robot.stopForIdle();
      await robot.disconnect({ stopFirst: false });
      clearRobotIdleTimer();
      clearRobotIdleStopTimer();
      toast("Nova disconnected");
    } catch (error) {
      toast(error.message);
    }
  }

  async function copyRobotLog() {
    const text = robotLogLines.join("\n");
    if (!text) {
      toast("Protocol log is empty.");
      return;
    }
    try {
      await navigator.clipboard.writeText(text);
      toast("Protocol log copied");
    } catch (_) {
      const area = document.createElement("textarea");
      area.value = text;
      document.body.appendChild(area);
      area.select();
      document.execCommand?.("copy");
      area.remove();
      toast("Protocol log copied");
    }
  }

  function handleUnexpectedRobotDisconnect(event) {
    clearRobotIdleTimer();
    clearRobotIdleStopTimer();
    robotIdleStopIssued = false;
    renderRobotIdleSettings();
    if (event.detail?.expected) return;
    if (drillRecordingRun) {
      drillRecordingRun.endReason ||= "robot-disconnected";
      drillRecordingRun.stopRequested = true;
    }
    if (shotDatasetCaptureRunning) shotDatasetRequestedFinishReason = "robot-disconnected";
    if (playbackRunning || calibrationTestRunning) {
      const wasCalibrationTest = calibrationTestRunning;
      playbackRunning = false;
      calibrationTestRunning = false;
      playbackToken += 1;
      activeNodeRef = null;
      activeEdgeRef = null;
      if (wasCalibrationTest) {
        calibrationTestMessage = "Bluetooth lost during the test shot; the robot may finish the autonomous one-ball packet.";
      } else {
        els.runStatus.textContent = "Bluetooth lost while serving — the current robot batch may continue";
      }
      toast("Bluetooth disconnected while serving. Use the robot's physical stop/power control if it does not stop safely.");
      updatePlayButton();
      renderCalibrationTestShotPanel();
      renderGraph();
    }
  }

  function showFatalError(error) {
    console.error(error);
    const banner = document.createElement("div");
    banner.className = "fatal-banner";
    const message = error?.message || String(error);
    banner.textContent = `Table Tennis Robot Studio could not start: ${message}. If this is the GitHub Pages site, deploy the complete release together rather than individual files, then reload.`;
    document.body.appendChild(banner);
  }

  function openCalibrationWorkspace(tab = "guided") {
    setCalibrationTab(tab);
    renderCalibration();
    els.calibrationDialog.showModal();
  }

  function fullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
  }

  function updateFullscreenButton() {
    if (!els.fullscreenBtn) return;
    const active = Boolean(fullscreenElement());
    const label = active ? "Exit full screen" : "Enter full screen";
    els.fullscreenBtn.setAttribute("aria-label", label);
    els.fullscreenBtn.title = label;
    els.fullscreenBtn.setAttribute("aria-pressed", String(active));
  }

  async function toggleFullscreen() {
    try {
      if (fullscreenElement()) {
        const exit = document.exitFullscreen || document.webkitExitFullscreen;
        if (!exit) throw new Error("Fullscreen exit is not available");
        await exit.call(document);
      } else {
        const root = document.documentElement;
        const enter = root.requestFullscreen || root.webkitRequestFullscreen;
        if (!enter) throw new Error("Fullscreen is not available");
        await enter.call(root);
      }
    } catch (_) {
      toast("This browser does not allow full screen here.");
      updateFullscreenButton();
    }
  }

  function bindEvents() {
    els.fullscreenBtn?.addEventListener("click", () => { void toggleFullscreen(); });
    document.addEventListener("fullscreenchange", updateFullscreenButton);
    document.addEventListener("webkitfullscreenchange", updateFullscreenButton);
    updateFullscreenButton();
    els.developerMenuBtn.addEventListener("click", () => navigateApp("developer", { push:true }));
    els.developerBackBtn.addEventListener("click", goBackApp);
    els.robotConnectBtn.addEventListener("click", () => { void connectOrDisconnectRobot(); });
    els.robotDialogConnectBtn?.addEventListener("click", () => { void connectOrDisconnectRobot(); });
    els.robotStatusBtn.addEventListener("click", () => navigateApp("robot", { push: true }));
    els.robotDiagnosticsBtn?.addEventListener("click", () => { updateRobotUI(); els.robotDialog.showModal(); });
    els.closeRobotDialogBtn.addEventListener("click", () => {
      const canceledDatasetConnection = pendingRobotReason === "Record dataset" && shotDatasetCaptureRunning;
      clearPendingRobotAction();
      els.robotDialog.close();
      if (canceledDatasetConnection) void shotDatasetFinalizeAction?.("connection-canceled");
    });
    els.robotDialog.addEventListener("cancel", () => {
      const canceledDatasetConnection = pendingRobotReason === "Record dataset" && shotDatasetCaptureRunning;
      clearPendingRobotAction();
      if (canceledDatasetConnection) void shotDatasetFinalizeAction?.("connection-canceled");
    });
    els.robotRefreshStatusBtn.addEventListener("click", () => { void refreshRobotStatus(); });
    els.robotDisconnectBtn.addEventListener("click", () => { void disconnectRobotFromDialog(); });
    els.robotCopyLogBtn.addEventListener("click", () => { void copyRobotLog(); });
    if (robot) {
      robot.addEventListener("statechange", event => { analysisLog("robot-state", event.detail || robot.snapshot()); updateRobotUI(); });
      robot.addEventListener("log", event => appendRobotLog(event.detail));
      robot.addEventListener("ball", noteRobotShot);
      robot.addEventListener("disconnect", event => { analysisLog("robot-disconnect", event.detail || {}); handleUnexpectedRobotDisconnect(event); });
    }

    [els.topBackBtn, els.runBackBtn, els.editorBackBtn, els.robotBackBtn].filter(Boolean).forEach(button => button.addEventListener("click", goBackApp));
    els.runEditDrillBtn?.addEventListener("click", () => navigateApp("editor", { push: true }));
    els.editorRunBtn?.addEventListener("click", () => navigateApp("run", { push: true }));
    els.runDrillMenuBtn?.addEventListener("click", openDrillDetails);
    els.drillDetailsBtn?.addEventListener("click", openDrillDetails);
    $("recordAllBtn").addEventListener("click", () => updateDrillRecordingConfig({
      ...drillRecordingConfig, streams:Object.fromEntries(DRILL_RECORDING_STREAMS.map(key => [key, true])),
    }, true));
    $("recordSelectedBtn").addEventListener("click", () => updateDrillRecordingConfig(drillRecordingConfig, true));
    $("recordOffBtn").addEventListener("click", () => updateDrillRecordingConfig(drillRecordingConfig, false));
    $("drillRecordingFields").addEventListener("change", event => {
      const stream = event.target.dataset.drillCapture;
      if (stream) {
        const streams = { ...drillRecordingConfig.streams, [stream]:event.target.checked };
        updateDrillRecordingConfig({ ...drillRecordingConfig, streams }, Object.values(streams).some(Boolean));
      } else if (event.target === $("drillRecordingProfile")) {
        updateDrillRecordingConfig({ ...drillRecordingConfig, profile:event.target.value }, drillRecordingArmed);
      }
    });
    $("drillCameraPreviewBtn").addEventListener("click", () => { void openDrillCameraPreview(); });
    $("closeDrillCameraPreviewBtn").addEventListener("click", () => $("drillCameraPreviewDialog").close());
    $("drillCameraPreviewDialog").addEventListener("close", () => { void closeDrillCameraPreview(); });
    $("drillRecordingExportBtn").addEventListener("click", () => {
      if (drillRecordingSettingsLocked() || !lastDrillRecording?.stored) return;
      const { id, manifest, stored } = lastDrillRecording;
      globalThis.NativeApp.exportDrillRecording(id, JSON.stringify(manifest, null, 2),
        JSON.stringify(manifest.files.filter(file => file.sourceName !== stored)));
    });
    $("recordingStorageBtn").addEventListener("click", () => {
      renderRecordingStorage();
      $("recordingStorageDialog").showModal();
    });
    $("closeRecordingStorageBtn").addEventListener("click", () => $("recordingStorageDialog").close());
    $("chooseRecordingFolderBtn").addEventListener("click", () => {
      if (!drillRecordingSettingsLocked()) globalThis.NativeApp?.chooseDrillRecordingFolder?.();
    });
    $("useAutomaticRecordingStorageBtn").addEventListener("click", () => {
      if (drillRecordingSettingsLocked()) return;
      const settings = nativeJson("useAutomaticDrillStorage");
      if (settings?.error) toast(settings.error);
      renderRecordingStorage(settings);
    });
    els.inspectorBackBtn?.addEventListener("click", closeInspectorScreen);
    els.inspectorDeleteBtn?.addEventListener("click", () => deleteSelection());

    els.addNodeMenuBtn?.addEventListener("click", openAddNodeMenu);
    els.closeAddNodeDialogBtn?.addEventListener("click", () => els.addNodeDialog.close());
    els.addShotBtn.addEventListener("click", () => openAddNodeConfig("shot"));
    els.addServeBtn.addEventListener("click", () => openAddNodeConfig("serve"));
    els.addRandomBtn.addEventListener("click", () => openAddNodeConfig("random"));
    els.addDrillNodeBtn.addEventListener("click", () => openAddNodeConfig("drill"));
    els.addCounterBtn.addEventListener("click", () => openAddNodeConfig("counter"));
    els.deleteSelectionBtn.addEventListener("click", deleteSelection);
    els.fitBtn.addEventListener("click", fitGraph);

    els.trainingLibraryTab.addEventListener("click", () => selectTrainingLibrary());
    els.builtInLibraryTab.addEventListener("click", () => selectLibraryRoot("builtin"));
    els.myDrillsLibraryTab.addEventListener("click", () => selectLibraryRoot("user"));
    els.librarySearchInput.addEventListener("input", () => { libraryView.query = els.librarySearchInput.value; renderDrillList(); });
    els.newDrillBtn.addEventListener("click", createDrill);
    els.libraryMoreBtn?.addEventListener("click", () => { els.libraryAdvancedActions.open = !els.libraryAdvancedActions.open; });
    els.newFolderBtn.addEventListener("click", () => openFolderDialog("new"));
    els.renameFolderBtn.addEventListener("click", () => openFolderDialog("rename"));
    els.deleteFolderBtn.addEventListener("click", deleteCurrentFolder);
    els.folderSaveBtn.addEventListener("click", saveFolderDialog);
    els.folderNameInput.addEventListener("keydown", event => { if (event.key === "Enter") { event.preventDefault(); saveFolderDialog(); } });
    els.copyBuiltInBtn.addEventListener("click", () => { copyActiveBuiltInToMyDrills(); els.drillDetailsDialog.close(); navigateApp("editor", { push: true }); });
    els.moveDrillBtn.addEventListener("click", openMoveDrillDialog);
    els.moveDrillSaveBtn.addEventListener("click", moveActiveDrill);
    els.closeDrillDetailsBtn?.addEventListener("click", () => els.drillDetailsDialog.close());

    const saveDrillDetails = () => {
      if (!activeDrillEditable()) return;
      const drill = activeDrill(); if (!drill) return;
      drill.name = uniqueDrillName(els.drillNameInput.value, drill.id);
      drill.description = String(els.drillDescriptionInput.value || "").trim().slice(0, 600);
      drill.tags = [...new Set(String(els.drillTagsInput.value || "").split(",").map(tag => tag.trim()).filter(Boolean))].slice(0, 20);
      drill.robotPose = {
        ...drillPose(drill),
        x: clamp(els.drillRobotXInput.value, -3.5, 4.2, 0),
        y: clamp(els.drillRobotYInput.value, -2, 2, 0),
        yawDeg: clamp(els.drillRobotYawInput.value, -180, 180, 0),
      };
      commit();
      renderRunPage();
    };
    [els.drillNameInput, els.drillDescriptionInput, els.drillTagsInput, els.drillRobotXInput, els.drillRobotYInput, els.drillRobotYawInput].filter(Boolean).forEach(input => input.addEventListener("change", saveDrillDetails));
    els.duplicateDrillBtn.addEventListener("click", () => { duplicateActiveDrill(); els.drillDetailsDialog.close(); navigateApp("editor", { push: true }); });
    els.deleteDrillBtn.addEventListener("click", deleteActiveDrill);

    els.resetLiveTuningBtn.addEventListener("click", resetLiveTuning);
    els.saveEffectiveDrillBtn.addEventListener("click", saveEffectiveDrillAsNew);
    els.updateRobotPoseBtn.addEventListener("click", openPoseCalibration);
    els.developerAnalyzeShotBtn.addEventListener("click", () => { void openShotAnalysis(); });
    els.developerDatasetBtn.addEventListener("click", () => { void openShotAnalysis({ focusDataset:true }); });
    els.closeShotAnalysisBtn.addEventListener("click", () => { void closeShotAnalysis(); });
    els.shotAnalysisDialog.addEventListener("cancel", event => { event.preventDefault(); void closeShotAnalysis(); });
    els.shotAnalysisPlayBtn.addEventListener("click", () => { void togglePlaybackFromShotAnalysis(); });
    els.shotAnalysisSwitchCameraBtn.addEventListener("click", () => { void switchShotAnalysisCamera(); });
    els.shotAnalysisRecordBtn.addEventListener("click", () => { void toggleShotAnalysisRecording(); });
    els.shotAnalysisSnapshotBtn.addEventListener("click", () => { void captureShotAnalysisImage("still"); });
    els.shotAnalysisBackgroundBtn.addEventListener("click", () => { void captureShotAnalysisImage("background"); });
    els.shotAnalysisAutoCalibrateBtn.addEventListener("click", () => { void autoCalibrateShotAnalysis(); });
    els.shotAnalysisMarkTableBtn.addEventListener("click", beginShotAnalysisLandmarks);
    els.shotAnalysisResetTableBtn.addEventListener("click", resetShotAnalysisLandmarks);
    els.shotAnalysisCameraSide.addEventListener("change", () => {
      developerSettings.cameraSide = els.shotAnalysisCameraSide.value === "right" ? "right" : "left";
      developerSettings.calibration = null;
      shotAnalysisWorkingLandmarks = [];
      shotAnalysisMarking = false;
      saveDeveloperSettings();
      analysisLog("camera-side", { cameraSide:developerSettings.cameraSide, calibrationReset:true });
      renderShotAnalysisControls();
      toast("Camera side saved · mark the table for this viewpoint");
    });
    els.shotAnalysisShowProjectionInput.addEventListener("change", () => {
      developerSettings.showCalibrationProjection=els.shotAnalysisShowProjectionInput.checked;
      saveDeveloperSettings();
      drawShotAnalysisOverlay();
    });
    els.shotAnalysisOverlay.addEventListener("pointerdown", handleShotAnalysisLandmark);
    els.shotAnalysisVideo.addEventListener("loadedmetadata", drawShotAnalysisOverlay);
    els.shotAnalysisDownloadLogBtn.addEventListener("click", downloadShotAnalysisLog);
    els.shotAnalysisDownloadVideoBtn.addEventListener("click", downloadShotAnalysisVideo);
    els.shotDatasetDownloadBtn.addEventListener("click", downloadShotDatasetFiles);
    els.shotSingleCaptureBtn.addEventListener("click", () => { void startSingleBallCapture(); });
    els.shotTrackingExposure.addEventListener("change", () => {
      developerSettings.trackingExposureUs = Math.round(clamp(els.shotTrackingExposure.value, 500, 2000, 1000));
      saveDeveloperSettings();
      renderShotAnalysisControls();
    });
    els.shotDatasetStartBtn.addEventListener("click", () => { void startShotDatasetCapture(); });
    [els.shotDatasetRepetitions, els.shotDatasetInterval].forEach(input => {
      input.addEventListener("input", renderShotDatasetControls);
      input.addEventListener("change", () => {
        const config = shotDatasetConfigFromInputs();
        developerSettings.datasetRepetitions = config.repetitions;
        developerSettings.datasetIntervalSeconds = config.intervalSeconds;
        saveDeveloperSettings();
        renderShotDatasetControls();
      });
    });
    els.shotAnalysisNewSessionBtn.addEventListener("click", () => {
      void startNewShotAnalysisSession().catch(error => {
        analysisLog("new-session-error", { message:error.message });
        toast(`Could not start a new capture session: ${error.message}`);
      });
    });
    els.closePlacementChoiceBtn.addEventListener("click", () => els.placementChoiceDialog.close());
    els.placementChoiceDialog.addEventListener("click", event => {
      const placement = event.target.closest("[data-placement-choice]")?.dataset.placementChoice;
      if (!placement) return;
      els.placementChoiceDialog.close();
      beginPoseCalibrationForPlacement(placement);
    });
    els.closePoseCalibrationBtn.addEventListener("click", () => {
      if (calibrationTestRunning) void stopPlayback().then(closePoseCalibration); else closePoseCalibration();
    });
    els.cancelPoseCalibrationBtn.addEventListener("click", () => {
      if (calibrationTestRunning) void stopPlayback().then(closePoseCalibration); else closePoseCalibration();
    });
    els.savePoseCalibrationBtn.addEventListener("click", savePoseCalibration);
    els.poseCalibrationTableSvg.addEventListener("pointerdown", beginPoseCalibrationDrag);
    els.poseCalibrationTableSvg.addEventListener("pointermove", updatePoseCalibrationDrag);
    els.poseCalibrationTableSvg.addEventListener("pointerup", endPoseCalibrationDrag);
    els.poseCalibrationTableSvg.addEventListener("pointercancel", endPoseCalibrationDrag);
    els.poseCalibrationSideSvg.addEventListener("pointerdown", beginPoseSideDrag);
    els.poseCalibrationSideSvg.addEventListener("pointermove", updatePoseSideDrag);
    els.poseCalibrationSideSvg.addEventListener("pointerup", endPoseSideDrag);
    els.poseCalibrationSideSvg.addEventListener("pointercancel", endPoseSideDrag);
    els.poseTopViewBtn.addEventListener("click", () => setPoseCalibrationView("top"));
    els.poseSideViewBtn.addEventListener("click", () => setPoseCalibrationView("side"));
    els.poseCalibrationGuide.addEventListener("click", event => {
      const action = event.target.closest("[data-pose-action]")?.dataset.poseAction;
      if (action === "start") startPoseVerification();
      if (action === "fire") void fireCurrentPoseVerification();
      if (action === "measure-tilt") void capturePhoneTilt();
    });
    els.poseCalibrationGuide.addEventListener("input", event => {
      const key = event.target.dataset.poseInstallation;
      if (key) setPoseInstallationValue(key, finite(event.target.value, 0));
    });
    els.poseCalibrationGuide.addEventListener("pointerdown", event => {
      const map = event.target.closest(".pose-observation-map");
      if (!map) return;
      beginPoseMeasurementGesture(event, map);
    });
    els.poseCalibrationGuide.addEventListener("pointermove", updatePoseMeasurementGesture);
    els.poseCalibrationGuide.addEventListener("pointerup", endPoseMeasurementGesture);
    els.poseCalibrationGuide.addEventListener("pointercancel", endPoseMeasurementGesture);
    els.poseCalibrationGuide.addEventListener("wheel", event => {
      const map = event.target.closest(".pose-observation-map");
      if (map) zoomPoseMeasurementWithWheel(event, map);
    }, { passive:false });
    document.querySelectorAll("[data-tuning-key][data-tuning-delta]").forEach(button => {
      button.addEventListener("click", () => stepLiveTuning(button.dataset.tuningKey, finite(button.dataset.tuningDelta, 0)));
    });
    document.querySelectorAll("[data-tuning-range]").forEach(range => {
      range.addEventListener("input", () => setLiveTuning(range.dataset.tuningRange, finite(range.value, 0)));
    });

    els.graphViewport.addEventListener("pointerdown", onCanvasPointerDown);
    els.graphViewport.addEventListener("wheel", onGraphWheel, { passive: false });
    els.graphSurface.addEventListener("click", () => {
      if (performance.now() < suppressClickUntil || connectionDrag) return;
      selection = null;
      inspectorOpen = false;
      document.body.classList.remove("details-open");
      renderAll();
    });
    els.graphViewport.addEventListener("keydown", event => {
      if ((event.key === "Delete" || event.key === "Backspace") && selection) {
        event.preventDefault();
        deleteSelection();
      }
      if (event.key === "Escape") {
        selection = null;
        renderAll();
      }
    });

    els.playBtn.addEventListener("click", event => {
      // A mouse double-click emits two click events. The first activation is
      // the user's command; treating the second as the opposite command makes
      // Play appear broken and can race an in-flight Start. Keyboard and touch
      // activations remain available, including an intentional immediate Stop.
      if (event.detail > 1) return;
      if (calibrationFeedRunning) void stopGuidedFeed();
      else if (playbackRunning || calibrationTestRunning || robotIsActive() || drillRecordingRun) void stopPlayback();
      else void startPlayback({ useDrillRecording:true });
    });
    $("playOnceBtn").addEventListener("click", event => {
      if (event.detail > 1 || calibrationFeedRunning || robotIsActive()) return;
      void startPlayback({ useDrillRecording:true, finiteSets:1 });
    });

    els.calibrationBtn.addEventListener("click", () => openCalibrationWorkspace("guided"));
    els.robotSettingsShortcutBtn?.addEventListener("click", () => openCalibrationWorkspace("pose"));
    els.developerModeInput.addEventListener("change", () => {
      developerSettings.enabled = els.developerModeInput.checked;
      if (developerSettings.enabled) {
        developerSettings.retainLogs = true;
        developerSettings.retainVideo = true;
        developerSettings.retainImages = true;
        developerSettings.captureAudio = true;
      }
      saveDeveloperSettings();
      renderDeveloperSettings();
      if (developerSettings.enabled) {
        void refreshDeveloperStorageStatus();
        toast("Development mode enabled · debugging capture is on");
      } else {
        if (els.shotAnalysisDialog.open) void closeShotAnalysis();
        else void stopShotAnalysisCamera();
        toast("Developer mode disabled");
      }
    });
    [
      [els.shotCameraDistanceInput, "cameraDistanceCm"],
      [els.shotCameraHeightInput, "cameraHeightAboveNetCm"],
      [els.shotCameraPitchInput, "cameraPitchDeg"],
    ].forEach(([input, key]) => input.addEventListener("input", () => {
      developerSettings[key] = finite(input.value, developerSettings[key]);
      saveDeveloperSettings();
      renderDeveloperSettings();
      drawShotAnalysisOverlay();
    }));
    [
      [els.developerRetainLogsInput, "retainLogs"],
      [els.developerRetainVideoInput, "retainVideo"],
      [els.developerRetainImagesInput, "retainImages"],
      [els.developerCaptureAudioInput, "captureAudio"],
    ].forEach(([input, key]) => input.addEventListener("change", () => {
      developerSettings[key] = input.checked;
      saveDeveloperSettings();
      renderDeveloperSettings();
      analysisLog("retention-setting", { key, enabled:input.checked });
      void persistShotAnalysisSession("retention-setting");
      void refreshDeveloperStorageStatus();
    }));
    els.developerClearArtifactsBtn.addEventListener("click", () => {
      askConfirm(
        "Clear developer artifacts?",
        "This permanently removes retained shot-analysis logs, native videos, audio and images. Drill data and camera landmarks are not affected.",
        () => {
          void DeveloperShotAnalysis.clearArtifacts()
            .then(() => {
              const nativeResult = nativeJson("clearNativeCaptureMedia");
              if (nativeResult?.error) throw new Error(nativeResult.error);
              if (!shotAnalysisRecordingBusy()) {
                shotAnalysisNativeVideoName = "";
                shotAnalysisNativeVideoBytes = 0;
                if (shotAnalysisSession?.video?.transport === "android-camera2") shotAnalysisSession.video = null;
                shotAnalysisImages = shotAnalysisImages.filter(image => !image.nativeMediaName);
              }
              toast("Developer artifacts cleared");
              renderShotAnalysisControls();
              return refreshDeveloperStorageStatus();
            })
            .catch(error => toast(`Could not clear artifacts: ${error.message}`));
        },
        { actionLabel:"Clear artifacts", actionClass:"danger" }
      );
    });
    els.robotIdleStopInput?.addEventListener("change", () => {
      library.robotSettings = sanitizeRobotSettings({ ...library.robotSettings, stopAfterNoShotMinutes: els.robotIdleStopInput.value });
      saveLibrary();
      armRobotIdleStop();
      renderRobotIdleSettings();
      toast(library.robotSettings.stopAfterNoShotMinutes ? `Automatic STOP set to ${library.robotSettings.stopAfterNoShotMinutes} minutes` : "Automatic STOP turned off");
    });
    els.robotIdleDisconnectInput?.addEventListener("change", () => {
      library.robotSettings = sanitizeRobotSettings({ ...library.robotSettings, disconnectAfterIdleMinutes: els.robotIdleDisconnectInput.value });
      saveLibrary();
      noteRobotUse();
      renderRobotIdleSettings();
      toast(library.robotSettings.disconnectAfterIdleMinutes ? `Automatic disconnect set to ${library.robotSettings.disconnectAfterIdleMinutes} minutes` : "Automatic disconnect turned off");
    });
    els.playerModelSelect?.addEventListener("change", () => {
      if (!library.playerModels.some(model => model.id === els.playerModelSelect.value)) return;
      library.activePlayerModelId = els.playerModelSelect.value;
      commit({ message: `Using ${activePlayerModel().name} for Adaptive Auto timing` });
    });
    els.playerModelName?.addEventListener("change", () => updateActivePlayerModel({ name: els.playerModelName.value }));
    els.playerTimingSpeed?.addEventListener("input", () => {
      els.playerTimingSpeedOutput.textContent = `${els.playerTimingSpeed.value}%`;
    });
    els.playerTimingSpeed?.addEventListener("change", () => updateActivePlayerModel({ timingSpeedPct: els.playerTimingSpeed.value }));
    document.querySelectorAll("[data-player-model-field]").forEach(input => input.addEventListener("change", () => {
      updateActivePlayerModel({ [input.dataset.playerModelField]: input.value });
    }));
    els.newPlayerModelBtn?.addEventListener("click", () => {
      const id = makeId("player");
      const model = AdaptiveTiming.normalizePlayerModel({ ...AdaptiveTiming.DEFAULT_PLAYER_MODEL, id, name: `Player ${library.playerModels.length + 1}` }, id);
      library.playerModels.push(model);
      library.activePlayerModelId = id;
      commit({ message: "Player model created" });
    });
    els.duplicatePlayerModelBtn?.addEventListener("click", () => {
      const source = activePlayerModel();
      const id = makeId("player");
      library.playerModels.push(AdaptiveTiming.normalizePlayerModel({ ...source, id, name: `${source.name} copy` }, id));
      library.activePlayerModelId = id;
      commit({ message: "Player model duplicated" });
    });
    els.deletePlayerModelBtn?.addEventListener("click", () => {
      if (library.playerModels.length <= 1) return;
      library.playerModels = library.playerModels.filter(model => model.id !== library.activePlayerModelId);
      library.activePlayerModelId = library.playerModels[0].id;
      commit({ message: "Player model deleted" });
    });
    els.closeCalibrationBtn.addEventListener("click", () => {
      if (calibrationFeedRunning || calibrationTestRunning || robotIsActive()) void enterRobotIdleState("Leaving calibration");
      els.calibrationDialog.close();
    });
    bindCalibrationInputs();

    els.previewBtn.addEventListener("click", () => {
      const validation = validateDrill(activeDrill());
      if (!validation.valid) { toast("Fix drill errors before previewing."); return; }
      generateTrace();
      els.previewDialog.showModal();
    });
    els.closePreviewBtn.addEventListener("click", () => els.previewDialog.close());
    els.rerunPreviewBtn.addEventListener("click", generateTrace);
    els.runPreviewPreviousBtn.addEventListener("click", () => { runPreviewPage = Math.max(0, runPreviewPage - 1); renderRunPreview(); });
    els.runPreviewNextBtn.addEventListener("click", () => { runPreviewPage = Math.min(runPreviewCache?.positions?.length || 0, runPreviewPage + 1); renderRunPreview(); });
    els.runLandingPreview.addEventListener("pointerdown", event => { runPreviewPointerStart = { x: event.clientX, y: event.clientY, id: event.pointerId }; });
    els.runLandingPreview.addEventListener("pointerup", event => {
      if (!runPreviewPointerStart || runPreviewPointerStart.id !== event.pointerId) return;
      const dx = event.clientX - runPreviewPointerStart.x;
      const dy = event.clientY - runPreviewPointerStart.y;
      runPreviewPointerStart = null;
      if (Math.abs(dx) < 45 || Math.abs(dx) < Math.abs(dy)) return;
      runPreviewPage = dx < 0
        ? Math.min(runPreviewCache?.positions?.length || 0, runPreviewPage + 1)
        : Math.max(0, runPreviewPage - 1);
      renderRunPreview();
    });

    els.importBtn.addEventListener("click", () => els.importInput.click());
    els.importInput.addEventListener("change", () => {
      const file = els.importInput.files?.[0];
      if (file) importLibrary(file);
      els.importInput.value = "";
    });
    els.exportBtn.addEventListener("click", exportLibrary);

    document.querySelectorAll("[data-dialog-cancel]").forEach(button => button.addEventListener("click", () => button.closest("dialog")?.close()));

    els.confirmActionBtn.addEventListener("click", () => {
      const callback = confirmCallback;
      confirmCallback = null;
      confirmCancelCallback = null;
      if (callback) callback();
    });
    els.confirmDialog.addEventListener("close", () => {
      if (!confirmCallback) return;
      const cancel = confirmCancelCallback;
      confirmCallback = null;
      confirmCancelCallback = null;
      if (cancel) cancel();
    });

    syncVisualViewportHeight();
    window.addEventListener("resize", () => { syncVisualViewportHeight(); renderGraph(); drawShotAnalysisOverlay(); updateNativeCameraViewport(); });
    window.visualViewport?.addEventListener("resize", syncVisualViewportHeight);
    window.visualViewport?.addEventListener("scroll", syncVisualViewportHeight);
    els.shotAnalysisDialog?.querySelector(".shot-analysis-frame")?.addEventListener("scroll", updateNativeCameraViewport, { passive:true });
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") setTimeout(() => { void recoverShotAnalysisCamera("visibility-resume"); }, 150);
      else if (drillRecordingRun?.status === "recording") {
        drillRecordingRun.endReason ||= "app-hidden";
        if (drillRecordingRun.manifest.captureOnly) void automationStopDrillRecording();
        else void stopPlayback();
      }
    });
    window.addEventListener("pageshow", () => { setTimeout(() => { void recoverShotAnalysisCamera("pageshow"); }, 150); });
    const emergencyPageExit = () => {
      clearRobotIdleTimer();
      clearRobotIdleStopTimer();
      playbackRunning = false;
      calibrationTestRunning = false;
      calibrationFeedRunning = false;
      playbackToken += 1;
      calibrationFeedToken += 1;
      try { shotAnalysisStream?.getTracks?.().forEach(track => track.stop()); } catch (_) {}
      try { discardUnretainedNativeMedia(); } catch (_) {}
      try { if (shotAnalysisNativeCameraActive) globalThis.NativeApp?.stopNativeCamera?.("page-exit"); } catch (_) {}
      try { robot?.emergencyShutdown?.(); } catch (_) {}
    };
    window.addEventListener("pagehide", emergencyPageExit, { capture: true });
    window.addEventListener("beforeunload", emergencyPageExit, { capture: true });
  }

  const VISUAL_FIXTURE_NAMES = Object.freeze([
    "library", "run", "run-ball", "drill-recording-off", "drill-recording-on", "drill-recording-locked", "recording-storage",
    "editor-graph", "add-node", "add-random", "add-repeat",
    "add-subdrill", "shot-intuitive", "shot-manual", "serve-intuitive",
    "pose-calibration", "robot", "calibration", "shot-calibration", "skill-add", "skill-add-proposal", "skill-custom", "skill-custom-overview", "skill-quality-report",
    "skill-forehand-loop",
    "skill-forehand-loop-1", "skill-forehand-loop-2", "skill-forehand-loop-3", "skill-forehand-loop-4",
    "skill-forehand-loop-practice-1",
  ]);

  function prepareVisualFixtureScroll(name) {
    const target = name === "editor-graph"
      ? els.graphViewport
      : name === "recording-storage"
        ? $("recordingStorageDialog")
      : name === "shot-intuitive" || name === "shot-manual" || name === "serve-intuitive"
        ? els.inspectorContent
        : ["add-node", "add-random", "add-repeat", "add-subdrill"].includes(name)
          ? els.addNodeDialog?.querySelector(".add-node-frame")
        : name === "pose-calibration"
          ? els.poseCalibrationDialog?.querySelector(".pose-calibration-frame")
          : name === "shot-calibration"
            ? els.shotAnalysisDialog?.querySelector(".shot-analysis-frame")
          : name === "calibration"
            ? els.calibrationDialog?.querySelector(".calibration-frame")
            : document.scrollingElement;
    if (!target) return;
    const requestedPage = Math.max(0, Number(new URLSearchParams(location.search).get("visualScrollPage")) || 0);
    const pageHeight = Math.max(1, target.clientHeight);
    const start = name === "editor-graph" ? target.scrollTop : 0;
    const rootScreen = name === "skill-forehand-loop-practice-1" || name.startsWith("drill-recording-")
      ? els.runScreen
      : name === "skill-forehand-loop" || name.startsWith("skill-forehand-loop-")
      ? els.libraryScreen
      : ({
      library: els.libraryScreen,
      run: els.runScreen,
      "run-ball": els.runScreen,
      robot: els.robotScreen,
    }[name]);
    let maximum = Math.max(0, target.scrollHeight - pageHeight);
    if (rootScreen) {
      const contentBottom = Math.max(
        ...[...rootScreen.querySelectorAll("*")]
          .filter(element => !["absolute", "fixed"].includes(getComputedStyle(element).position))
          .map(element => element.getBoundingClientRect())
          .filter(rect => rect.width > 0 && rect.height > 0)
          .map(rect => rect.bottom + window.scrollY),
      );
      maximum = Math.max(0, Math.ceil(contentBottom - innerHeight));
    } else if (name === "editor-graph") {
      const end = syntheticEndpointPositions(activeDrill()).end;
      maximum = Math.max(start, Math.ceil((end.y + 100) * graphZoom - pageHeight));
    }
    const pages = Math.max(1, 1 + Math.ceil(Math.max(0, maximum - start) / pageHeight));
    const page = Math.min(requestedPage, pages - 1);
    const scrollTop = Math.min(maximum, start + page * pageHeight);
    if (rootScreen) {
      window.scrollTo(0, 0);
      rootScreen.style.transform = `translateY(${-scrollTop}px)`;
    } else if (target === document.scrollingElement) window.scrollTo({ left: 0, top: scrollTop, behavior: "auto" });
    else target.scrollTo({ left: target.scrollLeft, top: scrollTop, behavior: "auto" });
    document.body.dataset.visualScrollPages = String(pages);
    document.body.dataset.visualScrollPage = String(page);
    document.body.dataset.visualScrollStart = String(start);
    document.body.dataset.visualScrollMaximum = String(maximum);
    document.body.dataset.visualScrollViewport = String(pageHeight);
  }

  function showVisualFixture(name) {
    if (!VISUAL_FIXTURE_NAMES.includes(name)) throw new Error(`Unknown visual fixture: ${name}`);
    document.querySelectorAll("dialog[open]").forEach(dialog => dialog.close());
    drillRecordingFixture = "";
    recordingStorageFixture = name === "recording-storage";
    document.body.classList.remove("details-open", "ball-details");
    selection = null;
    inspectorOpen = false;

    const selectBuiltIn = drillName => {
      const drill = builtInCatalog.drills.find(candidate => candidate.name === drillName);
      if (!drill) throw new Error(`Missing visual fixture drill: ${drillName}`);
      library.activeDrillSource = "builtin";
      library.activeDrillId = drill.id;
      return drill;
    };

    if (name === "library") {
      libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: null };
      navigateApp("library", { push: false });
      renderAll();
    } else if (name === "skill-quality-report") {
      libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: null };
      navigateApp("library", { push: false });
      renderAll();
      setTimeout(() => globalThis.dispatchEvent(new CustomEvent("ttrs:skill-quality-tests")), 0);
    } else if (["skill-add", "skill-add-proposal", "skill-custom", "skill-custom-overview"].includes(name)) {
      libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: null };
      navigateApp("library", { push: false });
      renderAll();
      setTimeout(() => {
        globalThis.dispatchEvent(new CustomEvent("ttrs:skill-ai", { detail: {} }));
        if (name === "skill-add") return;
        const prompt = document.getElementById("skillPrompt");
        const generate = document.getElementById("skillGenerateBtn");
        if (!prompt || !generate) return;
        prompt.value = ["skill-custom", "skill-custom-overview"].includes(name)
          ? "Teach me an aggresive forehand step aroun dopening straight down the line"
          : "I want to improve my forehand counterloop against medium topspin.";
        generate.click();
        if (["skill-custom", "skill-custom-overview"].includes(name)) setTimeout(() => {
          document.getElementById("skillSaveBtn")?.click();
          if (name === "skill-custom-overview") setTimeout(() => document.querySelector(".training-back")?.click(), 0);
        }, 0);
      }, 0);
    } else if (name === "skill-forehand-loop") {
      libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: "forehand-loop" };
      navigateApp("library", { push: false });
      renderAll();
    } else if (name === "skill-forehand-loop-practice-1") {
      const fixtureDrill = builtInCatalog.drills.find(drill => drill.training?.pathId === "forehand-loop" && drill.training.stageNumber === 1);
      if (!fixtureDrill) throw new Error("Missing forehand loop practice stage 1");
      selectBuiltIn(fixtureDrill.name);
      navigateApp("run", { push: false });
      renderAll();
    } else if (name.startsWith("skill-forehand-loop-")) {
      const stageNumber = Number(name.at(-1));
      const fixtureDrill = builtInCatalog.drills.find(drill => drill.training?.pathId === "forehand-loop" && drill.training.stageNumber === stageNumber);
      if (!fixtureDrill) throw new Error(`Missing forehand loop stage ${stageNumber}`);
      libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: "forehand-loop", trainingStageNumber: stageNumber };
      navigateApp("library", { push: false });
      renderAll();
    } else if (name === "run") {
      const requestedIndex = Number(new URLSearchParams(location.search).get("visualDrillIndex"));
      const fixtureDrill = Number.isInteger(requestedIndex) && requestedIndex >= 0
        ? builtInCatalog.drills[requestedIndex]
        : builtInCatalog.drills.find(candidate => candidate.name === "Drill: Forehand / backhand alternating");
      if (!fixtureDrill) throw new Error(`Missing visual fixture drill index: ${requestedIndex}`);
      selectBuiltIn(fixtureDrill.name);
      navigateApp("run", { push: false });
      renderAll();
      document.body.dataset.visualBuiltinCount = String(builtInCatalog.drills.length);
      document.body.dataset.visualBuiltinIndex = String(builtInCatalog.drills.indexOf(fixtureDrill));
    } else if (name.startsWith("drill-recording-")) {
      selectBuiltIn("Drill: Forehand / backhand alternating");
      drillRecordingFixture = name.slice("drill-recording-".length);
      drillRecordingArmed = drillRecordingFixture !== "off";
      drillRecordingConfig = drillRecordingOptions({
        streams:Object.fromEntries(DRILL_RECORDING_STREAMS.map(key => [key, drillRecordingArmed])),
      });
      navigateApp("run", { push:false });
      renderAll();
      updatePlayButton();
    } else if (name === "recording-storage") {
      navigateApp("robot", { push:false });
      $("recordingStorageBtn").click();
    } else if (name === "run-ball") {
      selectBuiltIn("Drill: Variable topspin rally");
      navigateApp("run", { push: false });
      renderAll();
      runPreviewPage = 1;
      renderRunPreview();
    } else if (name === "editor-graph") {
      selectBuiltIn("Match: Weighted rally");
      navigateApp("editor", { push: false, allowBuiltInEditor: true });
      renderAll();
    } else if (name === "shot-intuitive" || name === "shot-manual") {
      const drill = selectBuiltIn("Shot: Topspin to forehand");
      navigateApp("editor", { push: false, allowBuiltInEditor: true });
      selection = { kind: "node", id: drill.startNodeId };
      openInspectorScreen();
      shotEditorMode = name === "shot-manual" ? "manual" : "intuitive";
      renderInspector();
    } else if (name === "serve-intuitive") {
      const drill = selectBuiltIn("Serve: Short backspin to backhand");
      shotEditorMode = "intuitive";
      navigateApp("editor", { push: false, allowBuiltInEditor: true });
      selection = { kind: "node", id: drill.startNodeId };
      openInspectorScreen();
    } else if (name === "pose-calibration") {
      selectBuiltIn("Drill: Forehand / backhand alternating");
      navigateApp("run", { push: false });
      renderAll();
      beginPoseCalibrationForPlacement("table");
    } else if (["add-node", "add-random", "add-repeat", "add-subdrill"].includes(name)) {
      const drill = defaultDrill("New drill");
      library.drills.push(drill);
      library.activeDrillSource = "user";
      library.activeDrillId = drill.id;
      navigateApp("editor", { push: false, allowBuiltInEditor: true });
      renderAll();
      openAddNodeMenu();
      const configType = {
        "add-random": "random",
        "add-repeat": "counter",
        "add-subdrill": "drill",
      }[name];
      if (configType) openAddNodeConfig(configType);
    } else if (name === "robot") {
      navigateApp("robot", { push: false });
      renderAll();
    } else if (name === "calibration") {
      navigateApp("robot", { push: false });
      openCalibrationWorkspace("guided");
    } else if (name === "shot-calibration") {
      const table = library.calibration?.table || { length:2.74, width:1.525, netHeight:.1525 };
      const pose = {
        alongM:0, distanceM:1.6, heightAboveTableM:.65,
        yawDeg:0, downDeg:18, rollDeg:0, fovScale:1.1, netStringThicknessM:.0042,
      };
      developerSettings.enabled = true;
      developerSettings.cameraSide = "left";
      developerSettings.showCalibrationProjection = true;
      shotAnalysisNativeCameraActive = true;
      shotAnalysisNativeCameraId = "visual-fixture-camera";
      shotAnalysisNativeVideoSize = { width:390, height:520 };
      shotAnalysisNativeCameraInfo = { focalLengthsMm:[], physicalSizeMm:null };
      developerSettings.cameraDistanceCm = 160;
      developerSettings.cameraHeightAboveNetCm = 50;
      developerSettings.cameraPitchDeg = 18;
      const fixtureImage = { width:390, height:520 };
      const landmarks = fittedCalibrationLandmarks(pose, fixtureImage, table);
      developerSettings.calibration = {
        landmarks,
        homography:DeveloperShotAnalysis.tableHomography(landmarks, table, developerSettings.cameraSide),
        method:"projected-model", pose,
        quality:{ confidence:"high", score:.82, frameScores:[.81,.82,.83], captureSize:{width:4000,height:2250}, refinementSize:{width:2560,height:1440}, captureSource:"camera2-full-resolution-jpeg" },
        colourModel:{ white:{median:[228,231,224]}, table:{median:[30,76,75]} },
        netStringThicknessMm:4.2,
        camera:{ cameraId:shotAnalysisNativeCameraId, width:390, height:520, horizontalFovDeg:78 },
        cameraSide:developerSettings.cameraSide,
        updatedAt:"2026-10-12T12:00:00.000Z",
      };
      document.body.dataset.visualFixture = name;
      ensureShotAnalysisSession();
      renderDeveloperSettings();
      els.shotAnalysisDialog.showModal();
      renderShotAnalysisControls();
    }

    document.body.dataset.visualFixture = name;
    window.scrollTo(0, 0);
    // Fixture state must be complete before Chromium's one-shot screenshot.
    // Reading layout here makes scroll dimensions available without a timer.
    void document.body.offsetHeight;
    if (name === "editor-graph") {
      fitGraph();
      const endpoints = syntheticEndpointPositions(activeDrill());
      els.graphViewport.scrollTo({
        left: Math.max(0, endpoints.start.x * graphZoom - els.graphViewport.clientWidth / 2),
        top: Math.max(0, (endpoints.start.y - 24) * graphZoom),
        behavior: "auto",
      });
    }
    prepareVisualFixtureScroll(name);
    globalThis.__TTRS_VISUAL_FIXTURE_READY = name;
  }

  const AUTOMATION_FAST_HEAVY_CONDITIONS = Object.freeze([
    Object.freeze({ id:"heavy-topspin-a", presetKey:"heavyTopspin" }),
    Object.freeze({ id:"fast-deep-left-a", presetKey:"fastDeepForehand" }),
    Object.freeze({ id:"fast-deep-right-a", presetKey:"fastDeepBackhand" }),
    Object.freeze({ id:"heavy-topspin-b", presetKey:"heavyTopspin" }),
    Object.freeze({ id:"fast-deep-left-b", presetKey:"fastDeepForehand" }),
    Object.freeze({ id:"fast-deep-right-b", presetKey:"fastDeepBackhand" }),
    Object.freeze({ id:"topspin-left", presetKey:"topspinForehand" }),
    Object.freeze({ id:"topspin-right", presetKey:"topspinBackhand" }),
    Object.freeze({ id:"deep-underspin", presetKey:"deepBackspinCenter" }),
    Object.freeze({ id:"medium-no-spin", presetKey:"noSpinCenter" }),
  ]);

  let autoCalibrationRequestRunning=false,lastCameraCalibrationError=null;
  function automationStartAutoCalibration(options={}){
    if(autoCalibrationRequestRunning||shotAnalysisCalibrationRunning)throw new Error('Camera calibration is already running');
    if(shotAnalysisRecordingBusy()||shotDatasetCaptureRunning)throw new Error('Stop recording or dataset capture before calibrating');
    globalThis.NativeApp?.enterShotAnalysisLandscape?.();
    autoCalibrationRequestRunning=true;lastCameraCalibrationError=null;
    void (async()=>{
      if(!shotAnalysisCameraOn())await startShotAnalysisCamera(String(options.cameraId||''));
      await autoCalibrateShotAnalysis();
    })().catch(error=>{lastCameraCalibrationError=error.message;}).finally(()=>{autoCalibrationRequestRunning=false;});
    return {accepted:true};
  }

  function automationStatus() {
    const recentBallEvents = (shotAnalysisSession?.events || [])
      .filter(event => event.type === "robot-ball-event")
      .slice(-12)
      .map(event => ({ epochMs:event.epochMs, monotonicMs:event.monotonicMs, detail:event.detail }));
    return {
      buildId:globalThis.__TTRS_BUILD_ID || null,
      calibration:{running:autoCalibrationRequestRunning||shotAnalysisCalibrationRunning,error:lastCameraCalibrationError,
        message:els.shotCalibrationProgressTitle?.textContent||'',fraction:Number(els.shotCalibrationProgressBar?.value||0),
        result:developerSettings.calibration?{updatedAt:developerSettings.calibration.updatedAt,pose:developerSettings.calibration.pose,quality:developerSettings.calibration.quality}:null},
      sessionId:shotAnalysisSession?.id || null,
      captureStarting:shotDatasetCaptureStarting,
      captureRunning:shotDatasetCaptureRunning,
      playbackRunning,
      delivered:shotDatasetDelivered,
      dataset:safeAnalysisValue(shotAnalysisSession?.dataset || null),
      video:safeAnalysisValue(shotAnalysisSession?.video || null),
      images:shotAnalysisImages.map(({ blob, ...metadata }) => safeAnalysisValue(metadata)),
      recentBallEvents:safeAnalysisValue(recentBallEvents),
      robot:safeAnalysisValue(robot?.snapshot?.() || null),
      nativeCamera:nativeJson("getNativeCameraState"),
      nativeAudio:nativeJson("getNativeAudioState"),
    };
  }

  async function automationConnectRobot() {
    if (!robot) throw new Error("Robot controller is unavailable.");
    if (!robot.connected || !robot.authenticated) await robot.connect({ headless:true });
    armRobotIdleStop();
    noteRobotUse();
    return safeAnalysisValue(robot.snapshot());
  }

  async function automationStartDataset(options = {}) {
    if (shotDatasetCaptureRunning || shotDatasetCaptureStarting) throw new Error("A dataset capture is already active.");
    await automationConnectRobot();
    developerSettings.enabled = true;
    developerSettings.captureAudio = options.captureAudio !== false;
    developerSettings.retainLogs = true;
    developerSettings.retainVideo = true;
    developerSettings.retainImages = true;
    developerSettings.trackingExposureUs = Math.round(clamp(finite(options.exposureUs, developerSettings.trackingExposureUs), 500, 2000) / 100) * 100;
    saveDeveloperSettings();
    const profile = options.profile === "balanced" ? "balanced" : "fast-heavy";
    shotDatasetAutomationConfig = {
      profile,
      repetitions:Math.round(clamp(finite(options.repetitions, 20), 1, 20)),
      intervalSeconds:Math.round(clamp(finite(options.intervalSeconds, 1.25), .7, 2) * 100) / 100,
      conditions:profile === "balanced" ? DATASET_SHOT_CONDITIONS : AUTOMATION_FAST_HEAVY_CONDITIONS,
      requestedAt:new Date().toISOString(),
    };
    void startShotDatasetCapture();
    return { accepted:true, config:safeAnalysisValue(shotDatasetAutomationConfig) };
  }

  async function automationStopDataset(reason = "automation-stop") {
    if (!shotDatasetCaptureRunning && !shotDatasetCaptureStarting) return automationStatus();
    shotDatasetRequestedFinishReason = String(reason || "automation-stop");
    await stopPlayback();
    await shotDatasetFinalizeAction?.(shotDatasetRequestedFinishReason);
    if (shotDatasetFinalizePromise) await shotDatasetFinalizePromise;
    return automationStatus();
  }

  let cameraSweepOperation = null;
  let calibrationCaptureOperation = null;

  function calibrationCaptureStatus(operationId = "") {
    const operation = calibrationCaptureOperation;
    if (!operation || (operationId && operation.id !== operationId)) return { operationId:operationId || null, status:"unknown" };
    return safeAnalysisValue({ operationId:operation.id, status:operation.status, phase:operation.phase,
      completed:operation.captures.length, total:operation.plan.length, captures:operation.captures,
      error:operation.error || null, cancelRequested:operation.cancelRequested, startedAt:operation.startedAt, updatedAt:operation.updatedAt,
      timeBudgetMs:operation.timeBudgetMs, captureBudgetMs:operation.captureBudgetMs, actualDurationMs:operation.actualDurationMs,
      incompleteReason:operation.incompleteReason || null, cleanupErrors:operation.cleanupErrors || [], motion:operation.motion || null, motionSourceName:operation.motionSourceName || null, exposureSelection:operation.exposureSelection || null });
  }

  function cancelCalibrationCapture(operationId) {
    const operation = calibrationCaptureOperation;
    if (!operation || operation.id !== String(operationId || "") || operation.status !== "running") return { accepted:false };
    operation.cancelRequested = true;
    operation.updatedAt = new Date().toISOString();
    if (operation.activeRequestId) try { globalThis.NativeApp?.cancelNativeCalibrationStill?.(operation.activeRequestId); } catch (_) {}
    return { accepted:true, operationId:operation.id };
  }

  function startCalibrationCapture(options = {}) {
    if (calibrationCaptureOperation?.status === "running" || cameraSweepOperation?.status === "running") throw new Error("A camera experiment is already active.");
    if (!isNativeAndroidHost() || typeof globalThis.NativeApp?.captureNativeCalibrationStill !== "function") throw new Error("This Android build does not expose exact-metadata calibration still capture.");
    if (shotDatasetCaptureRunning || shotDatasetCaptureStarting || shotSingleCaptureRunning) throw new Error("A robot dataset or shot capture is active.");
    const mode = options.mode === "bracket" ? "bracket" : "probe";
    const timeBudgetMs = Math.round(clamp(finite(options.timeBudgetMs, 12000), 4000, 30000));
    const repeatCount = timeBudgetMs < 12000 ? 2 : 3;
    const exposureUs = mode === "probe" ? [100_000] : Array.from({ length:repeatCount }, () => [25_000, 100_000, 250_000]).flat();
    const plan = exposureUs.map((value, index) => ({ index, exposureTimeNs:value * 1000, iso:100 }));
    const id = String(options.operationId || ("calibration-capture-" + Date.now())).replace(/[^A-Za-z0-9._-]/g, "_");
    const operation = calibrationCaptureOperation = { id, mode, plan, captures:[], status:"running", phase:"starting", cancelRequested:false, activeRequestId:"", error:null, startedAt:new Date().toISOString(), updatedAt:new Date().toISOString() };
    operation.promise = (async () => {
      let startedHere = false;
      let initialState = null;
      let terminalStatus = "error";
      let motionStarted = false;
      operation.timeBudgetMs = timeBudgetMs;
      operation.captureBudgetMs = timeBudgetMs * .45;
      operation.cleanupErrors = [];
      const began = performance.now();
      const hardDeadline = setTimeout(() => {
        operation.incompleteReason = "hard-deadline";
        cancelCalibrationCapture(id);
      }, timeBudgetMs + 8000);
      try {
        initialState = nativeJson("getNativeCameraState") || {};
        if (initialState.recording || initialState.profile === "camera-settings-sweep") throw new Error("Stop the active recording or sweep profile before calibration.");
        if (initialState.cameraOpen && options.cameraId != null && String(initialState.cameraId) !== String(options.cameraId)) throw new Error("The open camera does not match the requested calibration camera.");
        if (!initialState.cameraOpen) {
          const metadata = nativeJson("getCameraMetadata") || {};
          const back = (metadata.cameras || []).find(camera => camera.lensFacing === "back");
          const cameraId = String(options.cameraId ?? back?.cameraId ?? "");
          operation.phase = "opening-camera";
          await nativeCameraCommand("startNativeCamera", "camera-started", cameraId, false);
          startedHere = true;
        }
        if (operation.cancelRequested) throw Object.assign(new Error("Calibration capture canceled."), { name:"AbortError" });
        operation.phase = "metering-focus";
        if (initialState.profile === "tracking-locked") await nativeCameraCommand("setNativeTrackingProfile", "camera-profile-applied", false, initialState.trackingExposureTimeNs / 1000);
        await nativeCameraCommand("setNativeCalibrationProfile", "camera-profile-applied", false);
        await new Promise(resolve => setTimeout(resolve, 400));
        await nativeCameraCommand("setNativeCalibrationProfile", "camera-profile-applied", true);
        const metered = nativeJson("getNativeCameraState")?.appliedSettings || {};
        const focusDistanceDiopters = options.focusDistanceDiopters!=null&&Number.isFinite(Number(options.focusDistanceDiopters))?Math.max(0,Number(options.focusDistanceDiopters)):(metered.focusDistanceDiopters != null && Number.isFinite(Number(metered.focusDistanceDiopters)) ? Number(metered.focusDistanceDiopters) : null);
        if (focusDistanceDiopters == null) throw new Error("No measured focus distance was reported after table-scene metering.");
        if (mode === "bracket") {
          const cameraInfo = (nativeJson("getCameraMetadata")?.cameras || []).find(camera => String(camera.cameraId) === String(nativeJson("getNativeCameraState")?.cameraId));
          const isoRange = cameraInfo?.sensitivityIsoRange;
          const shutterRange = cameraInfo?.exposureTimeRangeNs;
          const meteredProduct = Number(metered.exposureTimeNs) * Number(metered.iso);
          if (!isoRange || !shutterRange || !(meteredProduct > 0)) throw new Error("Metered exposure and camera ranges are required for a calibration bracket.");
          const maxExposure = Math.min(250_000_000, shutterRange.upper);
          const candidates = [...new Set([isoRange.lower,100,200,400].map(iso => Math.round(clamp(iso,isoRange.lower,isoRange.upper))))].sort((a,b) => a-b);
          const iso = candidates.find(value => meteredProduct / value <= maxExposure) ?? candidates.at(-1);
          const middle = clamp(meteredProduct / iso, shutterRange.lower, maxExposure);
          const exposures = [...new Set([middle/4,middle,middle*4].map(value => {
            const bounded = clamp(value,shutterRange.lower,maxExposure);
            const rounded = bounded >= 10_000_000 ? Math.round(bounded / 10_000_000) * 10_000_000 : Math.round(bounded);
            return Math.round(clamp(rounded,shutterRange.lower,maxExposure));
          }))];
          if (exposures.length < 2) throw new Error("Camera range cannot provide distinct bracket exposures.");
          operation.exposureCount = exposures.length;
          operation.exposureSelection = { meteredExposureNs:metered.exposureTimeNs, meteredIso:metered.iso, selectedIso:iso, exposuresNs:exposures };
          operation.plan.splice(0,operation.plan.length,...Array.from({length:repeatCount},() => exposures).flat().map((exposureTimeNs,index) => ({index,exposureTimeNs,iso})));
        }
        if (nativeMotionCaptureActive) throw new Error("Another sensor capture is active.");
        const motionStart = nativeJson("startMotionCapture", id);
        if (!motionStart || motionStart.error) throw new Error(motionStart?.error || "IMU capture unavailable.");
        motionStarted = true;
        nativeMotionCaptureActive = true;
        const captureBegan = performance.now();
        let groupStarted = captureBegan;
        let groupLatencyMs = 0;
        for (const item of operation.plan) {
          // Stop only between complete exposure groups; retain incomplete groups on hard cancel.
          if (mode === "bracket" && item.index % operation.exposureCount === 0) {
            if (item.index && performance.now() - captureBegan + groupLatencyMs > operation.captureBudgetMs) {
              operation.incompleteReason = "capture-budget-insufficient-for-next-complete-group";
              break;
            }
            groupStarted = performance.now();
          }
          if (operation.cancelRequested) throw Object.assign(new Error("Calibration capture canceled."), { name:"AbortError" });
          operation.phase = "still-" + (item.index + 1) + "-of-" + operation.plan.length;
          operation.updatedAt = new Date().toISOString();
          const captureId = id + "-" + mode + "-" + String(item.index + 1).padStart(2, "0");
          const pending = nativeCameraCommand("captureNativeCalibrationStill", "still-captured", captureId, JSON.stringify({ ...item, focusDistanceDiopters, unrotated:true }));
          operation.activeRequestId = activeNativeCalibrationRequestId;
          const detail = await pending;
          operation.activeRequestId = "";
          if (!detail?.imageTimestampNs || !detail?.appliedSettings?.sensorTimestampNs) throw new Error("Still JPEG did not return matched image and CaptureResult timestamps.");
          const applied = detail.appliedSettings;
          const exposureApplied = Number(applied.exposureTimeNs);
          const isoApplied = Number(applied.iso);
          const focusApplied = Number(applied.focusDistanceDiopters);
          const matchedTimestamp = detail.imageTimestampNs === applied.sensorTimestampNs;
          const controlsApplied = [applied.exposureTimeNs, applied.iso, applied.focusDistanceDiopters].every(value => value != null && Number.isFinite(Number(value)))
            && Math.abs(exposureApplied - item.exposureTimeNs) <= Math.max(100_000, item.exposureTimeNs * .08)
            && Math.abs(isoApplied - item.iso) <= 10
            && Math.abs(focusApplied - focusDistanceDiopters) <= Math.max(.05, focusDistanceDiopters * .05);
          operation.captures.push({ captureId, sourceName:detail.sourceName, width:detail.width, height:detail.height, bytes:detail.bytes,
            imageTimestampNs:detail.imageTimestampNs, sensorTimestampNs:applied.sensorTimestampNs,
            requestedExposureTimeNs:item.exposureTimeNs, appliedExposureTimeNs:exposureApplied,
            requestedIso:item.iso, appliedIso:isoApplied, requestedFocusDistanceDiopters:focusDistanceDiopters,
            appliedFocusDistanceDiopters:applied.focusDistanceDiopters, appliedSettings:applied,
            matchedTimestamp, controlsApplied });
          operation.updatedAt = new Date().toISOString();
          if (mode === "bracket" && item.index % operation.exposureCount === operation.exposureCount - 1) groupLatencyMs = performance.now() - groupStarted;
          if (!matchedTimestamp) throw new Error("Still JPEG and capture-result timestamps did not match exactly.");
          if (!controlsApplied) throw new Error("Camera did not apply the requested shutter, ISO, or focus value; the captured evidence was retained.");
        }
        if (operation.cancelRequested) throw Object.assign(new Error("Calibration capture canceled."), { name:"AbortError" });
        terminalStatus = operation.captures.length === operation.plan.length ? "complete" : "incomplete";
        operation.phase = "finalizing";
      } catch (error) {
        operation.error = String(error?.message || error);
        terminalStatus = operation.incompleteReason === "hard-deadline" ? "incomplete" : error?.name === "AbortError" || operation.cancelRequested ? "canceled" : "error";
        operation.phase = "finalizing";
      } finally {
        operation.activeRequestId = "";
        clearTimeout(hardDeadline);
        if (motionStarted) {
          try {
            const batch = nativeJson("stopMotionCapture");
            if (!batch || batch.error) throw new Error(batch?.error || "IMU results unavailable.");
            operation.motion = { ...CameraExtrinsicCalibration.motionStability(batch.samples || []), droppedSamples:batch.droppedSamples || 0 };
            const stored = nativeJson("storeDeveloperText", id + "-motion.json", JSON.stringify(batch));
            if (!stored?.sourceName || stored.error) throw new Error(stored?.error || "Could not retain IMU samples.");
            operation.motionSourceName = stored.sourceName;
            if (terminalStatus === "complete" && !operation.motion.stable) {
              terminalStatus = "incomplete";
              operation.incompleteReason = operation.motion.gyroSamples < 4 ? "imu-unavailable" : "imu-motion-detected";
            }
          } catch (error) { operation.cleanupErrors.push(String(error?.message || error)); }
          finally { nativeMotionCaptureActive = false; }
        }
        try {
          await nativeCameraCommand("setNativeCalibrationProfile", "camera-profile-applied", initialState?.profile === "calibration-locked");
          if (initialState?.profile === "tracking-locked") await nativeCameraCommand("setNativeTrackingProfile", "camera-profile-applied", true, initialState.trackingExposureTimeNs / 1000);
        } catch (error) { operation.cleanupErrors.push(String(error?.message || error)); }
        if (startedHere) try { await nativeCameraCommand("stopNativeCamera", ["camera-stopped", "camera-suspended"]); } catch (error) { operation.cleanupErrors.push(String(error?.message || error)); }
        if (operation.cleanupErrors.length) terminalStatus = "error";
        operation.actualDurationMs = performance.now() - began;
        operation.status = terminalStatus;
        operation.phase = terminalStatus;
        operation.updatedAt = new Date().toISOString();
      }
    })();
    return { accepted:true, operationId:id, status:operation.status, mode, plannedCaptures:plan.length };
  }

  function automationCameraSweepStatus(operationId = "") {
    const operation = cameraSweepOperation;
    if (!operation || (operationId && operation.id !== operationId)) return { operationId:operationId || null, status:"unknown" };
    return safeAnalysisValue({ operationId:operation.id, status:operation.status, phase:operation.phase,
      startedAt:operation.startedAt, updatedAt:operation.updatedAt, result:operation.result || null,
      error:operation.error || null, cancelRequested:operation.cancelRequested });
  }

  function automationCancelCameraSweep(operationId) {
    const operation = cameraSweepOperation;
    if (!operation || operation.id !== String(operationId || "")) return { accepted:false, reason:"unknown-operation" };
    if (["complete", "error", "canceled"].includes(operation.status)) return { accepted:false, reason:"terminal", status:operation.status };
    operation.cancelRequested = true;
    operation.updatedAt = new Date().toISOString();
    operation.cancelWake?.();
    return { accepted:true, operationId:operation.id };
  }

  function automationStartCameraSweepCase(options = {}) {
    if (cameraSweepOperation && !["complete", "error", "canceled"].includes(cameraSweepOperation.status)) {
      throw new Error("A camera sweep operation is already active.");
    }
    if (calibrationCaptureOperation?.status === "running") throw new Error("A calibration capture operation is already active.");
    const id = String(options.operationId || `camera-operation-${Date.now()}`).replace(/[^A-Za-z0-9._-]/g, "_");
    globalThis.NativeApp?.enterShotAnalysisLandscape?.();
    const operation = cameraSweepOperation = { id, status:"running", phase:"starting", startedAt:new Date().toISOString(), updatedAt:new Date().toISOString(), cancelRequested:false, result:null, error:null, cancelWake:null };
    operation.promise = automationExecuteCameraSweepCase(options, operation).then(result => {
      operation.result = result;
      operation.status = result.status === "canceled" ? "canceled" : result.status === "complete" ? "complete" : "error";
      operation.phase = operation.status;
      operation.updatedAt = new Date().toISOString();
    }).catch(error => {
      operation.error = String(error?.message || error);
      operation.status = "error";
      operation.phase = "error";
      operation.updatedAt = new Date().toISOString();
    });
    return { accepted:true, operationId:id, status:operation.status };
  }

  async function automationRunCameraSweepCase(options = {}) {
    const accepted = automationStartCameraSweepCase(options);
    await cameraSweepOperation.promise;
    return automationCameraSweepStatus(accepted.operationId);
  }

  async function automationExecuteCameraSweepCase(options = {}, operation = null) {
    if (shotDatasetCaptureRunning || shotDatasetCaptureStarting || shotSingleCaptureRunning) {
      throw new Error("Another camera experiment is active.");
    }
    if (!isNativeAndroidHost() || typeof globalThis.NativeApp?.configureNativeCameraSweep !== "function") {
      throw new Error("This Android build does not expose the Camera2 sweep API.");
    }
    const captureId = String(options.captureId || `camera-sweep-${Date.now()}`).replace(/[^A-Za-z0-9._-]/g, "_");
    const cameraId = String(options.cameraId ?? "");
    const durationMs = Math.round(clamp(finite(options.durationMs, 1800), 500, 15000));
    const settleMs = Math.round(clamp(finite(options.settleMs, 900), 100, 10000));
    const configuration = {
      enabled:true,
      highSpeed:Boolean(options.highSpeed),
      manual:Boolean(options.manual),
      width:Math.round(clamp(finite(options.width, 1920), 176, 7680)),
      height:Math.round(clamp(finite(options.height, 1080), 144, 4320)),
      fps:Math.round(clamp(finite(options.fps, options.highSpeed ? 120 : 30), 1, 1000)),
      aeCompensation:Number.isFinite(Number(options.aeCompensation)) ? Math.round(Number(options.aeCompensation)) : null,
      exposureTimeUs:Number.isFinite(Number(options.exposureTimeUs)) ? Math.round(Number(options.exposureTimeUs)) : null,
      iso:Number.isFinite(Number(options.iso)) ? Math.round(Number(options.iso)) : null,
      focusDistanceDiopters:options.focusDistanceDiopters!=null&&Number.isFinite(Number(options.focusDistanceDiopters))?Math.max(0,Number(options.focusDistanceDiopters)):null,
    };
    let record = {
      schema:"table-tennis-robot-studio/camera-settings-sweep-case/v1",
      captureId,
      requestedAt:new Date().toISOString(),
      requested:{ cameraId, durationMs, settleMs, captureAudio:Boolean(options.captureAudio), ...configuration },
      cameraMetadata:nativeJson("getCameraMetadata"),
    };
    const checkCanceled = () => {
      if (operation?.cancelRequested) {
        const error = new Error("Camera sweep operation canceled.");
        error.name = "AbortError";
        throw error;
      }
    };
    const pause = ms => new Promise((resolve, reject) => {
      const timer = setTimeout(() => { operation && (operation.cancelWake = null); resolve(); }, ms);
      if (operation) operation.cancelWake = () => { clearTimeout(timer); operation.cancelWake = null; reject(Object.assign(new Error("Camera sweep operation canceled."), { name:"AbortError" })); };
    });
    try {
      checkCanceled();
      if (operation) { operation.phase = "configuring"; operation.updatedAt = new Date().toISOString(); }
      if (shotAnalysisCameraOn()) await stopShotAnalysisCamera();
      const configured = nativeJson("configureNativeCameraSweep", JSON.stringify(configuration));
      if (!configured || configured.error) throw new Error(configured?.error || "Camera sweep configuration failed.");
      record.configured = configured;
      record.cameraStarted = await nativeCameraCommand("startNativeCamera", "camera-started", cameraId, Boolean(options.captureAudio));
      checkCanceled();
      if (operation) { operation.phase = "settling"; operation.updatedAt = new Date().toISOString(); }
      await pause(settleMs);
      checkCanceled();
      record.previewState = nativeJson("getNativeCameraState");
      record.recordingStarted = await nativeCameraCommand("startNativeRecording", "recording-started", captureId);
      if (operation) { operation.phase = "recording"; operation.updatedAt = new Date().toISOString(); }
      await pause(durationMs);
      checkCanceled();
      record.recordingState = nativeJson("getNativeCameraState");
      record.recordingStopped = await nativeCameraCommand("stopNativeRecording", "recording-stopped");
      record.frameMetadata = nativeJson("drainNativeFrameMetadata");
      record.finishedAt = new Date().toISOString();
      record.status = "complete";
    } catch (error) {
      record.status = error?.name === "AbortError" ? "canceled" : "error";
      record.error = String(error?.message || error);
      try {
        const state = nativeJson("getNativeCameraState");
        if (state?.recording) await nativeCameraCommand("stopNativeRecording", "recording-stopped");
        record.frameMetadata ||= nativeJson("drainNativeFrameMetadata");
      } catch (_) {}
    } finally {
      try {
        if (nativeJson("getNativeCameraState")?.cameraOpen) {
          await nativeCameraCommand("stopNativeCamera", ["camera-stopped", "camera-suspended"]);
        }
      } catch (_) {}
      try { nativeJson("configureNativeCameraSweep", JSON.stringify({ enabled:false })); } catch (_) {}
      const stored = nativeJson("storeDeveloperText", `${captureId}.json`, JSON.stringify(record, null, 2));
      record.stored = stored;
    }
    return safeAnalysisValue({
      captureId,
      status:record.status,
      error:record.error || null,
      requested:record.requested,
      configured:record.configured || null,
      previewState:record.previewState || null,
      recordingStarted:record.recordingStarted || null,
      recordingState:record.recordingState || null,
      recordingStopped:record.recordingStopped || null,
      stored:record.stored || null,
      frameCount:record.frameMetadata?.frames?.length || 0,
      status:record.status,
    });
  }

  function automationStoreSessionLog() {
    if (!shotAnalysisSession) throw new Error("There is no shot-analysis session to store.");
    const filename = `${shotAnalysisSession.id}.json`;
    if (typeof globalThis.NativeApp?.storeDeveloperText !== "function") {
      throw new Error("This Android build does not expose direct developer artifact storage.");
    }
    return globalThis.NativeApp.storeDeveloperText(filename, JSON.stringify(shotAnalysisLogObject(), null, 2));
  }

  globalThis.TableTennisRobotStudio = {
    visualFixtureNames: [...VISUAL_FIXTURE_NAMES],
    showVisualFixture,
    getLibrary: () => library,
    getActiveDrill: () => activeDrill(),
    drillToIntuitivePlan,
    materializeIntuitiveDrillPlan,
    getAiFeasibilityGuide,
    getCustomSkill: id => {
      const skill = library.skills.find(item => item.id === id);
      if (!skill) return null;
      return { ...skill, stages: trainingStages(id).map(drill => ({ ...drill.training, drill: JSON.parse(JSON.stringify(drill)) })) };
    },
    saveCustomSkillProposal,
    materializeIntuitiveSkillProposal,
    deleteCustomSkill,
    getAiContext,
    getAiActionCatalog,
    performAiAction,
    isActiveBuiltIn: () => isActiveBuiltIn(),
    validateDrill,
    saveLibrary,
    renderAll,
    showVisualFixture,
    visualFixtureNames: VISUAL_FIXTURE_NAMES,
    navigateApp,
    toast,
    askConfirm,
    copyActiveBuiltInToMyDrills,
    cloneDrillForUser,
    uniqueDrillName,
    makeId,
    robot,
    automation:Object.freeze({
      startAutoCalibration:automationStartAutoCalibration,
      status:automationStatus,
      connectRobot:automationConnectRobot,
      startDataset:automationStartDataset,
      stopDataset:automationStopDataset,
      startDrillRecording:automationStartDrillRecording,
      stopDrillRecording:automationStopDrillRecording,
      drillRecordingStatus,
      runCameraSweepCase:automationRunCameraSweepCase,
      startCameraSweepCase:automationStartCameraSweepCase,
      cameraSweepStatus:automationCameraSweepStatus,
      cancelCameraSweep:automationCancelCameraSweep,
      startCalibrationCapture,
      calibrationCaptureStatus,
      cancelCalibrationCapture,
      storeSessionLog:automationStoreSessionLog,
      sessionLog:() => shotAnalysisLogObject(),
    }),
    protocol: Protocol,
    requestRobotConnection,
    stopPlayback,
    startPlayback,
    compileRobotSet,
    buildRobotExecutionPlan,
    predictTrajectory,
    estimatedNovaSettings,
    profileShotVariation,
    benchmarkShotVariation(count = 24) {
      const drill = activeDrill();
      const node = drill?.nodes.find(candidate => candidate.type === "shot");
      if (!node) return { ok: false, reason: "The active drill has no shot." };
      const prediction = predictTrajectory(node.params);
      const clearanceCm = Number.isFinite(prediction.net?.clearanceM) ? prediction.net.clearanceM * 100 : 8;
      const benchmarkNode = {
        ...node,
        variation: ShotVariation.normalizeVariation({
          enabled: true,
          placement: { depthCm: 12, lateralCm: 15 },
          clearance: { minCm: Math.max(.2, clearanceCm - 2), maxCm: clearanceCm + 2 },
          speed: { minMps: node.params.speedMps - .7, maxMps: node.params.speedMps + .7 },
          spin: { minRps: node.params.spinRps - 6, maxRps: node.params.spinRps + 6 },
        }, node.params, prediction.net?.clearanceM),
      };
      return profileShotVariation(benchmarkNode, count);
    },
    benchmarkRuntimeSolver(count = 24) {
      const drill = activeDrill();
      const node = drill?.nodes.find(candidate => candidate.type === "shot");
      if (!drill || !node) return { ok: false, reason: "The active drill has no direct shot." };
      const referencePose = drillPose(drill);
      const simulatedPose = { x: referencePose.x + .03, y: referencePose.y - .02, yawDeg: referencePose.yawDeg + 1 };
      const basePrediction = predictTrajectory(node.params, calibrationAtPose(referencePose));
      const iterations = Math.max(1, Math.min(200, Math.round(count)));
      let evaluations = 0;
      let feasible = 0;
      const started = performance.now();
      for (let index = 0; index < iterations; index += 1) {
        const result = DrillAdjustments.applyShotTuning(node.params, { speedPct: 6, spinPct: 5, clearancePct: 5 },
          candidate => predictTrajectory(candidate, calibrationAtPose(simulatedPose)),
          { ...liveTuningOptions(), basePrediction, forceSolve: true, preserveClearance: true });
        evaluations += result.evaluations || 0;
        if (result.feasible) feasible += 1;
      }
      const elapsedMs = performance.now() - started;
      return { ok: feasible === iterations, iterations, feasible, evaluations, elapsedMs, millisecondsPerShot: elapsedMs / iterations };
    },
    exportGuidedMeasurements,
    addUserDrill(drill) {
      const allIds = new Set([...(builtInCatalog?.drills || []).map(item => item.id), ...library.drills.map(item => item.id), String(drill?.id || "")]);
      const clean = sanitizeDrill(drill, allIds);
      clean.id = makeId("drill");
      clean.folderId = null;
      library.drills.push(clean);
      library.activeDrillSource = "user";
      library.activeDrillId = clean.id;
      saveLibrary();
      renderAll();
      return clean;
    },
    replaceActiveUserDrill(drill) {
      if (isActiveBuiltIn()) throw new Error("Built-in drills are read-only");
      const current = activeDrill();
      const allIds = new Set([...(builtInCatalog?.drills || []).map(item => item.id), ...library.drills.map(item => item.id)]);
      const clean = sanitizeDrill({ ...drill, id: current.id, folderId: current.folderId }, allIds);
      const index = library.drills.findIndex(item => item.id === current.id);
      if (index < 0) throw new Error("Active user drill is missing");
      library.drills[index] = clean;
      saveLibrary(); renderAll(); return clean;
    },
  };

  try {
    assertRequiredElements();
    const missingRuntimeModules = [
      ["protocol", Protocol],
      ["BLE controller", RobotController],
      ["robot controller instance", robot],
      ["robot geometry", RobotGeometry],
      ["guided calibration", GuidedCalibration],
      ["launch model", LaunchModel],
      ["drill adjustments", DrillAdjustments],
      ["pose calibration", PoseCalibration],
      ["shot variation", ShotVariation],
      ["table bounce", TableBounce],
      ["adaptive timing", AdaptiveTiming],
      ["camera extrinsic calibration", CameraExtrinsicCalibration],
      ["developer shot analysis", DeveloperShotAnalysis],
    ].filter(([, value]) => !value).map(([name]) => name);
    if (missingRuntimeModules.length) {
      throw new Error(`runtime deployment is incomplete; missing ${missingRuntimeModules.join(", ")}`);
    }
    Protocol.selfTest();
    builtInCatalog = makeBuiltInCatalog();
    library = initializeLibrary();
    repairLibraryIfNeeded();
    liveTuning = loadLiveTuningPreference();
    // Start in guided training and resume only the last opened skill path.
    // The active drill may live elsewhere, but it must not silently replace
    // the player's learning context on launch.
    libraryView = { section: "training", root: "builtin", folderId: "builtin-root", query: "", trainingPathId: trainingProgress.lastPathId };
    bindEvents();
    els.graphWorld.style.transform = `scale(${graphZoom})`;
    els.graphSurface.style.width = `${SURFACE_WIDTH * graphZoom}px`;
    els.graphSurface.style.height = `${SURFACE_HEIGHT * graphZoom}px`;
    els.zoomIndicator.textContent = `${Math.round(graphZoom * 100)}%`;
    renderAll();
    navigateApp("library", { push: false });
    updateRobotUI();
    updatePlayButton();
    renderDeveloperSettings();
    if (developerSettings.enabled) void refreshDeveloperStorageStatus();
    appendRobotLog({ time: new Date(), direction: "info", message: "Protocol self-test passed; controller ready" });
    saveLibrary();
    if (startupNotice) setTimeout(() => toast(startupNotice), 100);
    if (new URLSearchParams(location.search).get("calibration") === "1") {
      setCalibrationTab("guided");
      renderCalibration();
      setTimeout(() => els.calibrationDialog.showModal(), 20);
    }
    const searchParams = new URLSearchParams(location.search);
    const visualFixture = searchParams.get("visualFixture");
    if (visualFixture) showVisualFixture(visualFixture);
    const runtimeProfileCount = Number(searchParams.get("profileRuntime"));
    if (Number.isFinite(runtimeProfileCount) && runtimeProfileCount > 0) {
      document.body.dataset.runtimeSolverProfile = JSON.stringify(globalThis.TableTennisRobotStudio.benchmarkRuntimeSolver(runtimeProfileCount));
    }
    globalThis.__TTRS_BOOT_OK = true;
  } catch (error) {
    globalThis.__TTRS_BOOT_ERROR = error?.message || String(error);
    showFatalError(error);
  }
})();
