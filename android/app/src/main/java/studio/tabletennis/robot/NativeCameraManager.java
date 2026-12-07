package studio.tabletennis.robot;

import android.Manifest;
import android.app.Activity;
import android.graphics.Bitmap;
import android.graphics.ImageFormat;
import android.graphics.Rect;
import android.hardware.camera2.CameraAccessException;
import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraConstrainedHighSpeedCaptureSession;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.hardware.camera2.CaptureResult;
import android.hardware.camera2.TotalCaptureResult;
import android.hardware.camera2.params.RggbChannelVector;
import android.hardware.camera2.params.ColorSpaceTransform;
import android.hardware.camera2.params.StreamConfigurationMap;
import android.media.MediaRecorder;
import android.media.MediaExtractor;
import android.media.MediaFormat;
import android.media.Image;
import android.media.ImageReader;
import android.os.Build;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Range;
import android.util.Size;
import android.view.PixelCopy;
import android.view.Surface;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.webkit.WebView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.DataOutputStream;
import java.security.MessageDigest;
import java.util.zip.Deflater;
import java.util.zip.DeflaterOutputStream;
import java.io.BufferedWriter;
import java.io.BufferedReader;
import java.io.FileReader;
import java.io.FileWriter;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

final class NativeCameraManager {
    static final int PERMISSION_REQUEST = 1003;
    private final Activity activity;
    private final NativeCameraPreview preview;
    private final SurfaceView previewView;
    private final WebView webView;
    private final CameraManager cameraManager;
    private final Map<String, File> mediaFiles = new ConcurrentHashMap<>();
    private final File captureDirectory;
    private final NativeDrillStorage drillStorage;
    private final List<JSONArray> frameMetadata = new ArrayList<>();
    private HandlerThread cameraThread;
    private Handler cameraHandler;
    private volatile CameraDevice camera;
    private CameraCaptureSession session;
    private Surface previewSurface;
    private MediaRecorder recorder;
    private File recordingFile;
    private Size previewSize;
    private Size recordingSize;
    private Size highSpeedRecordingSize;
    private Size stillSize;
    private Size analysisSize;
    private ImageReader stillReader;
    private ImageReader analysisReader;
    private File losslessYuvFile;
    private DataOutputStream losslessYuvOutput;
    private long losslessYuvFrames;
    private boolean losslessYuvRequested;
    private String losslessYuvError = "";
    private final List<JSONArray> analysisFrameDiagnostics = new ArrayList<>();
    private long droppedAnalysisFrames;
    private NativePcmRecorder pcmRecorder;
    private File pcmAudioFile;
    private File pcmMetadataFile;
    private int recordingFrameRate = 30;
    private int highSpeedFrameRate;
    private Range<Integer> highSpeedFpsRange;
    private boolean highSpeedRecordingActive;
    private long highSpeedCaptureCallbackCount;
    private String activeCameraId = "";
    private String startRequestId = "";
    private String pendingPermissionRequestId = "";
    private String pendingPreviewRequestId = "";
    private String pendingProfileRequestId = "";
    private String pendingMonitorExposureRequestId = "";
    private String pendingStillRequestId = "";
    private String pendingStillCaptureId = "";
    private JSONObject pendingStillOptions;
    private boolean pendingStillStrict;
    private boolean pendingStillWriting;
    private boolean calibrationStillSessionActive;
    private final StillCapturePairer<byte[], JSONObject> stillCapturePairer = new StillCapturePairer<>(2);
    private final ExecutorService stillIoExecutor = Executors.newSingleThreadExecutor(r -> new Thread(r, "RobotStudioStillIO"));
    private boolean calibrationProfileActive;
    private boolean trackingProfileActive;
    private long trackingExposureTimeNs = 1_000_000L;
    // Developer-only settings used by tools/sweep_camera_settings.py. They are
    // deliberately separate from the routine shot-analysis profile so a sweep
    // cannot silently change normal capture behaviour.
    private boolean sweepProfileActive;
    private boolean sweepHighSpeed;
    private boolean sweepManual;
    private boolean sweepLockWhiteBalance = true;
    private int sweepWidth = 3840;
    private int sweepHeight = 2160;
    private int sweepFrameRate = 30;
    private Integer sweepAeCompensation;
    private Long sweepExposureTimeNs;
    private Integer sweepIso;
    private String activeRecordingRequestTag="";
    private int metadataSamplingStride=1;
    private boolean sweepAllFrameResults;
    private boolean sweepLosslessYuv;
    private int recordingSequenceId = -1;
    private String drainingRecordingRequestId = "";
    private String pendingAudioRequestId = "";
    private String pendingAudioCaptureId = "";
    private Float sweepFocusDistance;
    private Float lastFocusDistance;
    private Long lastExposureTimeNs;
    private Integer lastIso;
    private JSONObject lastAppliedSettings;
    private volatile boolean cameraRequested;
    private boolean captureAudioRequested;
    private volatile boolean captureAudio;
    private volatile boolean recording;
    private long droppedFrameMetadata;
    private int viewportLeft = Integer.MIN_VALUE;
    private int viewportTop = Integer.MIN_VALUE;
    private int viewportWidth = -1;
    private int viewportHeight = -1;

    NativeCameraManager(Activity activity, NativeCameraPreview preview, WebView webView) {
        this(activity, preview, webView, new NativeDrillStorage(activity, webView));
    }

    NativeCameraManager(Activity activity, NativeCameraPreview preview, WebView webView, NativeDrillStorage drillStorage) {
        this.activity = activity;
        this.preview = preview;
        this.previewView = preview.surfaceView();
        this.webView = webView;
        this.cameraManager = activity.getSystemService(CameraManager.class);
        this.drillStorage = drillStorage;
        this.captureDirectory = new File(activity.getFilesDir(), "developer-captures");
        if (!captureDirectory.isDirectory()) captureDirectory.mkdirs();
        File[] existing = captureDirectory.listFiles(File::isFile);
        if (existing != null) for (File file : existing) mediaFiles.put(file.getName(), file);
        previewView.getHolder().addCallback(surfaceCallback);
        startThread();
    }

    void start(String requestId, String requestedCameraId, boolean withAudio) {
        activity.runOnUiThread(() -> {
            cameraRequested = true;
            startRequestId = requestId;
            activeCameraId = requestedCameraId == null ? "" : requestedCameraId;
            captureAudioRequested = withAudio;
            captureAudio = withAudio && hasMicrophonePermission();
            preview.setVisibility(android.view.View.VISIBLE);
            if (!hasPermissions(withAudio)) {
                pendingPermissionRequestId = requestId;
                activity.requestPermissions(requiredPermissions(withAudio), PERMISSION_REQUEST);
                return;
            }
            postCamera(this::openWhenReady);
        });
    }

    void onPermissionResult(int[] grantResults) {
        if (!pendingAudioRequestId.isEmpty()) {
            String requestId = pendingAudioRequestId;
            String captureId = pendingAudioCaptureId;
            pendingAudioRequestId = "";
            pendingAudioCaptureId = "";
            postCamera(() -> startStandaloneAudioNow(requestId, captureId));
            return;
        }
        String requestId = pendingPermissionRequestId;
        pendingPermissionRequestId = "";
        if (!hasCameraPermission()) {
            cameraRequested = false;
            startRequestId = "";
            activity.runOnUiThread(preview::hideAndClear);
            emit(error(requestId, "Camera permission is required for native capture."));
            return;
        }
        captureAudio = captureAudioRequested && hasMicrophonePermission();
        postCamera(this::openWhenReady);
    }

    private void openWhenReady() {
        if (!cameraRequested || !surfaceReady()) return;
        try { openCamera(); }
        catch (Exception error) { failCameraStart(startRequestId, error.getMessage()); }
    }

    @SuppressWarnings("MissingPermission")
    private void openCamera() throws Exception {
        closeCamera(false);
        if (cameraManager == null) throw new IllegalStateException("Camera2 is unavailable.");
        if (activeCameraId.isEmpty()) activeCameraId = chooseBackCamera();
        CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
        StreamConfigurationMap map = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
        if (map == null) throw new IllegalStateException("Camera stream configuration is unavailable.");
        int preferredWidth = sweepProfileActive ? sweepWidth : 3840;
        int preferredHeight = sweepProfileActive ? sweepHeight : 2160;
        // Prefer the full 4K 16:9 stream for routine offline evaluation. A
        // sweep may explicitly request another advertised recorder profile.
        previewSize = chooseSize(map.getOutputSizes(SurfaceHolder.class), preferredWidth, preferredHeight);
        recordingSize = chooseSize(map.getOutputSizes(MediaRecorder.class), preferredWidth, preferredHeight);
        highSpeedRecordingSize = null;
        highSpeedFrameRate = 0;
        highSpeedFpsRange = null;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            try {
                Size[] highSpeedSizes = map.getHighSpeedVideoSizes();
                if (highSpeedSizes != null && highSpeedSizes.length > 0) {
                    highSpeedRecordingSize = chooseSize(highSpeedSizes,
                            sweepProfileActive && sweepHighSpeed ? sweepWidth : 1280,
                            sweepProfileActive && sweepHighSpeed ? sweepHeight : 720);
                    Range<Integer>[] highSpeedRanges = map.getHighSpeedVideoFpsRangesFor(highSpeedRecordingSize);
                    if (highSpeedRanges != null) for (Range<Integer> range : highSpeedRanges) {
                        boolean requested = sweepProfileActive && sweepHighSpeed && range.getUpper() == sweepFrameRate;
                        boolean currentRequested = sweepProfileActive && sweepHighSpeed && highSpeedFrameRate == sweepFrameRate;
                        if ((requested && !currentRequested)
                                || (requested == currentRequested && (range.getUpper() > highSpeedFrameRate
                                || (range.getUpper() == highSpeedFrameRate && highSpeedFpsRange != null && range.getLower() > highSpeedFpsRange.getLower())))) {
                            highSpeedFrameRate = range.getUpper();
                            highSpeedFpsRange = range;
                        }
                    }
                    if (highSpeedFrameRate < 120) { highSpeedRecordingSize = null; highSpeedFrameRate = 0; highSpeedFpsRange = null; }
                }
            } catch (Exception ignored) { highSpeedRecordingSize = null; highSpeedFrameRate = 0; highSpeedFpsRange = null; }
        }
        if (sweepProfileActive && sweepHighSpeed) {
            if (highSpeedRecordingSize == null) throw new IllegalStateException("Requested constrained high-speed mode is unavailable.");
            recordingSize = highSpeedRecordingSize;
            previewSize = highSpeedRecordingSize;
        }
        if (!sweepAllFrameResults) {
            try {
                analysisSize = chooseSize(map.getOutputSizes(ImageFormat.YUV_420_888), 1280, 720);
                analysisReader = ImageReader.newInstance(analysisSize.getWidth(), analysisSize.getHeight(), ImageFormat.YUV_420_888, 3);
                analysisReader.setOnImageAvailableListener(this::consumeAnalysisFrame, cameraHandler);
            } catch (Exception ignored) { analysisSize = null; analysisReader = null; }
        }
        try {
            stillSize = chooseLargestSafeJpegSize(map.getOutputSizes(ImageFormat.JPEG), drillStorage.usableSpace(), Runtime.getRuntime().maxMemory());
            stillReader = ImageReader.newInstance(stillSize.getWidth(), stillSize.getHeight(), ImageFormat.JPEG, 2);
            stillReader.setOnImageAvailableListener(this::saveFullResolutionStill, cameraHandler);
        } catch (Exception ignored) { stillSize = null; stillReader = null; }
        long minimumFrameDuration = map.getOutputMinFrameDuration(MediaRecorder.class, recordingSize);
        recordingFrameRate = sweepProfileActive ? Math.max(1, sweepFrameRate)
                : minimumFrameDuration > 0 && minimumFrameDuration <= 17_000_000L ? 60 : 30;
        if (minimumFrameDuration > 0 && minimumFrameDuration > 1_000_000_000L / Math.max(1, recordingFrameRate)) {
            recordingFrameRate = Math.max(1, (int) Math.floor(1_000_000_000.0 / minimumFrameDuration));
        }
        Range<Integer>[] fpsRanges = characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES);
        boolean supportsSelectedRate = false;
        if (fpsRanges != null) for (Range<Integer> range : fpsRanges) if (range.contains(recordingFrameRate)) supportsSelectedRate = true;
        if (!supportsSelectedRate) recordingFrameRate = 30;
        runOnUiThreadAndWait(() -> {
            previewView.getHolder().setFixedSize(previewSize.getWidth(), previewSize.getHeight());
            updatePreviewLayout();
        });
        cameraManager.openCamera(activeCameraId, deviceCallback, cameraHandler);
    }

    private String chooseBackCamera() throws CameraAccessException {
        String fallback = null;
        for (String id : cameraManager.getCameraIdList()) {
            if (fallback == null) fallback = id;
            Integer facing = cameraManager.getCameraCharacteristics(id).get(CameraCharacteristics.LENS_FACING);
            if (facing != null && facing == CameraCharacteristics.LENS_FACING_BACK) return id;
        }
        if (fallback == null) throw new IllegalStateException("No camera is available.");
        return fallback;
    }

    private final SurfaceHolder.Callback surfaceCallback = new SurfaceHolder.Callback() {
        @Override public void surfaceCreated(SurfaceHolder holder) { if (cameraRequested && camera == null && hasCameraPermission()) postCamera(NativeCameraManager.this::openWhenReady); }
        @Override public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) { updatePreviewLayout(); }
        @Override public void surfaceDestroyed(SurfaceHolder holder) { if (cameraRequested) onHostPause(); else closeCamera(false); }
    };

    private final CameraDevice.StateCallback deviceCallback = new CameraDevice.StateCallback() {
        @Override public void onOpened(CameraDevice device) { camera = device; createPreviewSession(startRequestId); }
        @Override public void onDisconnected(CameraDevice device) { onCameraInterrupted("camera-disconnected"); }
        @Override public void onError(CameraDevice device, int code) {
            String requestId = startRequestId;
            emit(error(requestId, "Camera2 error " + code + "."));
            onCameraInterrupted("camera-disconnected");
        }
    };

    private void createPreviewSession(String requestId) {
        if (camera == null || !surfaceReady()) return;
        calibrationStillSessionActive = false;
        closeSession();
        previewSurface = previewView.getHolder().getSurface();
        try {
            List<Surface> outputs = new ArrayList<>();
            outputs.add(previewSurface);
            if (stillReader != null) outputs.add(stillReader.getSurface());
            camera.createCaptureSession(outputs, new CameraCaptureSession.StateCallback() {
                @Override public void onConfigured(CameraCaptureSession configured) {
                    session = configured;
                    try {
                        CaptureRequest.Builder builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                        builder.addTarget(previewSurface);
                        configureShotAnalysis(builder, calibrationProfileActive);
                        pendingPreviewRequestId = requestId == null ? "" : requestId;
                        session.setRepeatingRequest(builder.build(), captureCallback, cameraHandler);
                    } catch (Exception error) { failCameraStart(requestId, error.getMessage()); }
                }
                @Override public void onConfigureFailed(CameraCaptureSession failed) {
                    if (disableFullResolutionStill()) createPreviewSession(requestId);
                    else failCameraStart(requestId, "Could not configure native camera preview.");
                }
            }, cameraHandler);
        } catch (Exception error) {
            if (disableFullResolutionStill()) createPreviewSession(requestId);
            else failCameraStart(requestId, error.getMessage());
        }
    }

    void startRecording(String requestId, String captureId) {
        postCamera(() -> startRecordingNow(requestId, captureId));
    }

    void updateMonitorExposure(String requestId, int exposureUs, int iso) {
        postCamera(() -> {
            if (!recording || !highSpeedRecordingActive || !sweepManual || recorder == null
                    || !(session instanceof CameraConstrainedHighSpeedCaptureSession highSpeedSession)
                    || !pendingMonitorExposureRequestId.isEmpty()) {
                emit(error(requestId, "No active manual high-speed recording is ready for an exposure change."));
                return;
            }
            Long previousExposure = sweepExposureTimeNs;
            Integer previousIso = sweepIso;
            try {
                sweepExposureTimeNs = Math.max(1L, exposureUs) * 1_000L;
                sweepIso = Math.max(1, iso);
                String tag = "monitor-exposure-" + requestId;
                CaptureRequest.Builder request = camera.createCaptureRequest(CameraDevice.TEMPLATE_RECORD);
                request.addTarget(previewSurface);
                request.addTarget(recorder.getSurface());
                request.setTag(tag);
                configureHighSpeedRecording(request);
                recordingSequenceId = highSpeedSession.setRepeatingBurst(
                        highSpeedSession.createHighSpeedRequestList(request.build()), captureCallback, cameraHandler);
                activeRecordingRequestTag = tag;
                pendingMonitorExposureRequestId = requestId;
                cameraHandler.postDelayed(() -> {
                    if (requestId.equals(pendingMonitorExposureRequestId)) {
                        pendingMonitorExposureRequestId = "";
                        emit(error(requestId, "Camera2 did not confirm the requested exposure and ISO in time."));
                    }
                }, 450);
            } catch (Exception failure) {
                sweepExposureTimeNs = previousExposure;
                sweepIso = previousIso;
                emit(error(requestId, failure.getMessage()));
            }
        });
    }

    private void startRecordingNow(String requestId, String captureId) {
        if (camera == null || recording) { emit(error(requestId, recording ? "Recording is already active." : "Native camera is not ready.")); return; }
        try {
            // Routine experiments stay on the ordinary recorder. Constrained
            // high-speed capture is enabled only by the explicit developer sweep.
            highSpeedRecordingActive = sweepProfileActive && sweepHighSpeed && highSpeedRecordingSize != null;
            Size activeRecordingSize = highSpeedRecordingActive ? highSpeedRecordingSize : recordingSize;
            int activeFrameRate = highSpeedRecordingActive ? highSpeedFrameRate : recordingFrameRate;
            if (highSpeedRecordingActive) runOnUiThreadAndWait(() -> {
                previewView.getHolder().setFixedSize(activeRecordingSize.getWidth(), activeRecordingSize.getHeight());
                updatePreviewLayout();
            });
            recordingFile = drillStorage.outputFile(safeName(captureId) + ".mp4");
            losslessYuvRequested = sweepProfileActive && !highSpeedRecordingActive && sweepLosslessYuv;
            losslessYuvFrames = 0;
            losslessYuvError = "";
            if (losslessYuvRequested && analysisReader != null) {
                losslessYuvFile = drillStorage.outputFile(safeName(captureId) + "-yuv420.zlib");
                losslessYuvOutput = new DataOutputStream(new DeflaterOutputStream(
                        new FileOutputStream(losslessYuvFile), new Deflater(Deflater.BEST_SPEED), 1 << 16));
                losslessYuvOutput.writeInt(0x59555631); // YUV1
                losslessYuvOutput.writeInt(analysisReader.getWidth());
                losslessYuvOutput.writeInt(analysisReader.getHeight());
            } else {
                losslessYuvFile = null;
                losslessYuvOutput = null;
            }
            recorder = new MediaRecorder();
            recorder.setVideoSource(MediaRecorder.VideoSource.SURFACE);
            recorder.setOutputFormat(MediaRecorder.OutputFormat.MPEG_4);
            recorder.setOutputFile(recordingFile.getAbsolutePath());
            recorder.setVideoEncodingBitRate(highSpeedRecordingActive ? 16_000_000 : 12_000_000);
            recorder.setVideoFrameRate(activeFrameRate);
            recorder.setVideoSize(activeRecordingSize.getWidth(), activeRecordingSize.getHeight());
            recorder.setVideoEncoder(MediaRecorder.VideoEncoder.H264);
            CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
            Integer orientation = characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION);
            Integer facing = characteristics.get(CameraCharacteristics.LENS_FACING);
            if (orientation != null) {
                int rotation = activity.getWindowManager().getDefaultDisplay().getRotation();
                int deviceDegrees = rotation == Surface.ROTATION_90 ? 90 : rotation == Surface.ROTATION_180 ? 180 : rotation == Surface.ROTATION_270 ? 270 : 0;
                int hint = facing != null && facing == CameraCharacteristics.LENS_FACING_FRONT
                        ? (orientation + deviceDegrees) % 360
                        : (orientation - deviceDegrees + 360) % 360;
                recorder.setOrientationHint(hint);
            }
            recorder.prepare();
            Surface recordSurface = recorder.getSurface();
            closeSession();
            previewSurface = previewView.getHolder().getSurface();
            List<Surface> outputs = new ArrayList<>(Arrays.asList(previewSurface, recordSurface));
            if (!highSpeedRecordingActive && analysisReader != null) outputs.add(analysisReader.getSurface());
            CameraCaptureSession.StateCallback recordingCallback = new CameraCaptureSession.StateCallback() {
                @Override public void onConfigured(CameraCaptureSession configured) {
                    session = configured;
                    try {
                        synchronized (frameMetadata) { frameMetadata.clear(); droppedFrameMetadata = 0; }
                        synchronized (analysisFrameDiagnostics) { analysisFrameDiagnostics.clear(); droppedAnalysisFrames = 0; }
                        highSpeedCaptureCallbackCount = 0;
                        CaptureRequest.Builder builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_RECORD);
                        activeRecordingRequestTag="recording-"+captureId;
                        builder.setTag(activeRecordingRequestTag);
                        metadataSamplingStride=highSpeedRecordingActive && !sweepAllFrameResults ? 4 : 1;
                        builder.addTarget(previewSurface);
                        builder.addTarget(recordSurface);
                        if (!highSpeedRecordingActive && analysisReader != null) builder.addTarget(analysisReader.getSurface());
                        if (highSpeedRecordingActive) configureHighSpeedRecording(builder);
                        else configureShotAnalysis(builder, false);
                        if (highSpeedRecordingActive && Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                            CameraConstrainedHighSpeedCaptureSession highSpeedSession = (CameraConstrainedHighSpeedCaptureSession) session;
                            recordingSequenceId = highSpeedSession.setRepeatingBurst(highSpeedSession.createHighSpeedRequestList(builder.build()), captureCallback, cameraHandler);
                        } else recordingSequenceId = session.setRepeatingRequest(builder.build(), captureCallback, cameraHandler);
                        recorder.start();
                        if (captureAudio) startPcmAudio(captureId);
                        recording = true;
                        JSONObject detail = event("recording-started", requestId);
                        put(detail, "cameraId", activeCameraId);
                        put(detail, "width", activeRecordingSize.getWidth());
                        put(detail, "height", activeRecordingSize.getHeight());
                        put(detail, "frameRate", activeFrameRate);
                        put(detail, "highSpeed", highSpeedRecordingActive);
                        put(detail, "mimeType", "video/mp4");
                        put(detail, "audioEnabled", pcmRecorder != null && pcmRecorder.isRunning());
                        put(detail, "audioFormat", captureAudio ? "wav-pcm-s16le-48000-mono" : null);
                        put(detail, "analysisWidth", highSpeedRecordingActive || analysisSize == null ? null : analysisSize.getWidth());
                        put(detail, "analysisHeight", highSpeedRecordingActive || analysisSize == null ? null : analysisSize.getHeight());
                        put(detail, "losslessYuvRequested", losslessYuvRequested);
                        put(detail, "losslessYuvActive", losslessYuvOutput != null);
                        put(detail, "losslessYuvError", losslessYuvError.isEmpty() ? null : losslessYuvError);
                        put(detail, "trackingProfile", trackingProfileActive);
                        emit(detail);
                    } catch (Exception error) {
                        stopPcmAudio();
                        try { recorder.stop(); } catch (Exception ignored) {}
                        recording = false;
                        highSpeedRecordingActive = false;
                        releaseRecorder();
                        emit(error(requestId, error.getMessage()));
                        createPreviewSession("");
                    }
                }
                @Override public void onConfigureFailed(CameraCaptureSession failed) {
                    if (highSpeedRecordingActive) {
                        highSpeedRecordingActive = false;
                        releaseRecorder();
                        if (sweepProfileActive) {
                            recording = false;
                            emit(error(requestId, "Requested constrained high-speed session could not be configured."));
                            createPreviewSession("");
                        } else {
                            highSpeedRecordingSize = null;
                            highSpeedFrameRate = 0;
                            highSpeedFpsRange = null;
                            startRecordingNow(requestId, captureId);
                        }
                        return;
                    }
                    recording = false;
                    releaseRecorder();
                    finishLosslessYuvCapture();
                    if (disableAnalysisReader()) startRecordingNow(requestId, captureId);
                    else {
                        emit(error(requestId, "Could not configure native video recording."));
                        createPreviewSession("");
                    }
                }
            };
            if (highSpeedRecordingActive && Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                camera.createConstrainedHighSpeedCaptureSession(outputs, recordingCallback, cameraHandler);
            } else camera.createCaptureSession(outputs, recordingCallback, cameraHandler);
        } catch (Exception error) {
            boolean retryWithoutYuv = losslessYuvRequested;
            finishLosslessYuvCapture();
            recording = false;
            highSpeedRecordingActive = false;
            releaseRecorder();
            if (retryWithoutYuv && disableAnalysisReader()) startRecordingNow(requestId, captureId);
            else {
                emit(error(requestId, error.getMessage()));
                if (camera != null) createPreviewSession("");
            }
        }
    }

    void stopRecording(String requestId) {
        postCamera(() -> {
            if (!sweepAllFrameResults || !recording || session == null || recordingSequenceId < 0) {
                stopRecordingNow(requestId);
                return;
            }
            if (!drainingRecordingRequestId.isEmpty()) {
                emit(error(requestId, "Native recording is already stopping."));
                return;
            }
            try {
                // Camera2 may still deliver results for frames already sent to
                // the encoder. Keep collecting until the repeating sequence ends.
                drainingRecordingRequestId = requestId;
                session.stopRepeating();
                cameraHandler.postDelayed(() -> {
                    if (requestId.equals(drainingRecordingRequestId) && pcmRecorder != null) pcmRecorder.requestStop();
                }, 250L);
                cameraHandler.postDelayed(() -> {
                    if (requestId.equals(drainingRecordingRequestId)) finishRecordingDrain(false);
                }, 3000L);
            } catch (Exception error) { finishRecordingDrain(false); }
        });
    }

    private void finishRecordingDrain(boolean completed) {
        String requestId = drainingRecordingRequestId;
        if (!requestId.isEmpty()) stopRecordingNow(requestId, completed);
    }

    private void stopRecordingNow(String requestId) {
        stopRecordingNow(requestId, false);
    }

    private void stopRecordingNow(String requestId, boolean sequenceCompleted) {
        drainingRecordingRequestId = "";
        if (!recording) { emit(error(requestId, "Native recording is not active.")); return; }
        try { session.stopRepeating(); } catch (Exception ignored) {}
        if (sweepAllFrameResults && pcmRecorder != null) pcmRecorder.requestStop();
        try { recorder.stop(); }
        catch (Exception error) {
            JSONObject losslessYuv = finishLosslessYuvCapture();
            JSONObject pcmAudio = stopPcmAudio();
            if (recordingFile != null) recordingFile.delete();
            recording = false;
            highSpeedRecordingActive = false;
            releaseRecorder();
            if (sweepAllFrameResults) {
                JSONObject detail = event("recording-stopped", requestId);
                put(detail, "recordingError", error.getMessage());
                put(detail, "pcmAudio", pcmAudio);
                put(detail, "losslessYuv", losslessYuv);
                emit(detail);
            } else emit(error(requestId, "Native recording could not be finalized: " + error.getMessage()));
            createPreviewSession("");
            return;
        }
        boolean wasHighSpeed = highSpeedRecordingActive;
        recording = false;
        releaseRecorder();
        JSONObject losslessYuv = finishLosslessYuvCapture();
        JSONObject pcmAudio = stopPcmAudio();
        JSONObject detail = event("recording-stopped", requestId);
        attachVideoFile(detail);
        put(detail, "pcmAudio", pcmAudio);
        put(detail, "losslessYuv", losslessYuv);
        put(detail, "highSpeed", wasHighSpeed);
        put(detail, "cameraSequenceCompleted", sequenceCompleted);
        emit(detail);
        highSpeedRecordingActive = false;
        try {
            runOnUiThreadAndWait(() -> {
                previewView.getHolder().setFixedSize(previewSize.getWidth(), previewSize.getHeight());
                updatePreviewLayout();
            });
        } catch (Exception ignored) {}
        createPreviewSession("");
    }

    void captureStill(String requestId, String captureId) {
        postCamera(() -> captureStillNow(requestId, captureId, null, false));
    }

    void captureCalibrationStill(String requestId, String captureId, String optionsJson) {
        JSONObject options;
        try { options = new JSONObject(optionsJson == null ? "{}" : optionsJson); }
        catch (Exception error) { emit(error(requestId, "Invalid calibration still options: " + error.getMessage())); return; }
        postCamera(() -> captureStillNow(requestId, captureId, options, true));
    }

    void cancelCalibrationStill(String requestId) {
        postCamera(() -> {
            // Once paired, finish persisting and report the file before honoring cancellation.
            if (!pendingStillWriting) failPendingStill(requestId, "Calibration still capture canceled.");
        });
    }

    private void captureStillNow(String requestId, String captureId, JSONObject options, boolean strict) {
        if (strict) {
            if (recording || camera == null || session == null || stillReader == null || !pendingStillRequestId.isEmpty()) {
                emit(error(requestId, "Full-resolution Camera2 calibration still capture is unavailable; no preview screenshot fallback was used."));
                return;
            }
            pendingStillRequestId = requestId;
            pendingStillCaptureId = safeName(captureId);
            pendingStillOptions = options;
            pendingStillStrict = true;
            boolean reuseStillSession = calibrationStillSessionActive;
            calibrationStillSessionActive = true;
            cameraHandler.postDelayed(() -> {
                if (requestId.equals(pendingStillRequestId) && !pendingStillWriting) {
                    failPendingStill(requestId, "Timed out configuring or pairing the calibration JPEG.");
                }
            }, 8_000L);
            if (reuseStillSession) {
                submitCalibrationStill(session, requestId, options);
                return;
            }
            closeSession();
            try {
                camera.createCaptureSession(Arrays.asList(stillReader.getSurface()), new CameraCaptureSession.StateCallback() {
                    @Override public void onConfigured(CameraCaptureSession configured) {
                        if (!requestId.equals(pendingStillRequestId) || !pendingStillStrict) {
                            configured.close();
                            return;
                        }
                        session = configured;
                        submitCalibrationStill(configured, requestId, options);
                    }
                    @Override public void onConfigureFailed(CameraCaptureSession failed) {
                        failPendingStill(requestId, "Camera2 could not configure a JPEG-only calibration session.");
                    }
                }, cameraHandler);
            } catch (Exception error) { failPendingStill(requestId, "Could not create JPEG-only calibration session: " + error.getMessage()); }
            return;
        }
        if (!recording && camera != null && session != null && stillReader != null && pendingStillRequestId.isEmpty()) {
            try {
                pendingStillRequestId = requestId;
                pendingStillCaptureId = safeName(captureId);
                pendingStillStrict = false;
                CaptureRequest.Builder builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_STILL_CAPTURE);
                builder.addTarget(stillReader.getSurface());
                builder.setTag(requestId);
                configureShotAnalysis(builder, calibrationProfileActive);
                CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
                Integer orientation = characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION);
                if (orientation != null) builder.set(CaptureRequest.JPEG_ORIENTATION, jpegOrientation(orientation, characteristics.get(CameraCharacteristics.LENS_FACING)));
                builder.set(CaptureRequest.JPEG_QUALITY, (byte) 96);
                session.capture(builder.build(), new CameraCaptureSession.CaptureCallback() {
                    @Override public void onCaptureCompleted(CameraCaptureSession captureSession, CaptureRequest request, TotalCaptureResult result) {
                        Object tag = request.getTag();
                        if (tag instanceof String) pairStillResult((String) tag, result);
                    }
                    @Override public void onCaptureFailed(CameraCaptureSession captureSession, CaptureRequest request, android.hardware.camera2.CaptureFailure failure) {
                        String failedRequest = request.getTag() instanceof String ? (String) request.getTag() : pendingStillRequestId;
                        failPendingStill(failedRequest, "Full-resolution Camera2 still capture failed (reason " + failure.getReason() + ").");
                    }
                }, cameraHandler);
                cameraHandler.postDelayed(() -> {
                    if (requestId.equals(pendingStillRequestId) && !pendingStillWriting) failPendingStill(requestId, "Timed out pairing the still JPEG with its Camera2 capture result.");
                }, 8_000L);
                return;
            } catch (Exception error) {
                failPendingStill(requestId, error.getMessage());
            }
        }
        capturePreviewStill(requestId, captureId);
    }

    private void submitCalibrationStill(CameraCaptureSession configured, String requestId, JSONObject options) {
        try {
            CaptureRequest.Builder builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_STILL_CAPTURE);
            builder.addTarget(stillReader.getSurface());
            builder.setTag(requestId);
            if (options.optBoolean("automatic", false)) configureShotAnalysis(builder, false);
            else configureCalibrationStill(builder, options);
            Integer orientation = cameraManager.getCameraCharacteristics(activeCameraId).get(CameraCharacteristics.SENSOR_ORIENTATION);
            if (orientation != null) {
                int jpegRotation = jpegOrientation(orientation, cameraManager.getCameraCharacteristics(activeCameraId).get(CameraCharacteristics.LENS_FACING));
                if (options.optBoolean("unrotated",false)) jpegRotation=0;
                builder.set(CaptureRequest.JPEG_ORIENTATION, jpegRotation);
                put(options, "jpegOrientationDeg", jpegRotation);
            }
            builder.set(CaptureRequest.JPEG_QUALITY, (byte) 96);
            configured.capture(builder.build(), new CameraCaptureSession.CaptureCallback() {
                @Override public void onCaptureCompleted(CameraCaptureSession captureSession, CaptureRequest request, TotalCaptureResult result) {
                    Object tag = request.getTag();
                    if (tag instanceof String) pairStillResult((String) tag, result);
                }
                @Override public void onCaptureFailed(CameraCaptureSession captureSession, CaptureRequest request, android.hardware.camera2.CaptureFailure failure) {
                    failPendingStill(requestId, "Calibration JPEG capture failed (reason " + failure.getReason() + ").");
                }
            }, cameraHandler);
        } catch (Exception error) { failPendingStill(requestId, "Could not submit calibration JPEG request: " + error.getMessage()); }
    }

    private void configureCalibrationStill(CaptureRequest.Builder builder, JSONObject options) throws Exception {
        CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
        long requestedExposure = options.optLong("exposureTimeNs", 100_000_000L);
        int requestedIso = options.optInt("iso", 100);
        Float requestedFocus = options.has("focusDistanceDiopters") && !options.isNull("focusDistanceDiopters")
                ? (float) options.optDouble("focusDistanceDiopters") : lastFocusDistance;
        Range<Long> exposureRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE);
        Range<Integer> sensitivityRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE);
        Range<Float> focusRange = characteristics.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE) == null
                ? null : new Range<>(0f, characteristics.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE));
        long exposure = exposureRange == null ? requestedExposure : clamp(requestedExposure, exposureRange.getLower(), exposureRange.getUpper());
        int iso = sensitivityRange == null ? requestedIso : (int) clamp(requestedIso, sensitivityRange.getLower(), sensitivityRange.getUpper());
        builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO);
        int[] aeModes = characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_MODES);
        if (!contains(aeModes, CaptureRequest.CONTROL_AE_MODE_OFF)) throw new IllegalStateException("Camera does not expose AE_OFF for calibration still capture.");
        builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_OFF);
        builder.set(CaptureRequest.SENSOR_EXPOSURE_TIME, exposure);
        builder.set(CaptureRequest.SENSOR_SENSITIVITY, iso);
        long minDuration = stillSize == null ? 0L : cameraManager.getCameraCharacteristics(activeCameraId)
                .get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP).getOutputMinFrameDuration(ImageFormat.JPEG, stillSize);
        builder.set(CaptureRequest.SENSOR_FRAME_DURATION, Math.max(minDuration, exposure));
        int[] afModes = characteristics.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES);
        if (!contains(afModes, CaptureRequest.CONTROL_AF_MODE_OFF)) throw new IllegalStateException("Camera does not expose AF_OFF for calibrated focus.");
        if (requestedFocus == null) throw new IllegalStateException("No measured focus distance is available; focus must be metered before a calibration burst.");
        float focus = focusRange == null ? requestedFocus : Math.max(focusRange.getLower(), Math.min(focusRange.getUpper(), requestedFocus));
        builder.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_OFF);
        builder.set(CaptureRequest.LENS_FOCUS_DISTANCE, focus);
        int[] videoStabilization = characteristics.get(CameraCharacteristics.CONTROL_AVAILABLE_VIDEO_STABILIZATION_MODES);
        if (contains(videoStabilization, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF)) {
            builder.set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF);
        }
        int[] opticalStabilization = characteristics.get(CameraCharacteristics.LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION);
        if (contains(opticalStabilization, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF)) {
            builder.set(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF);
        }
        Boolean awbLockAvailable = characteristics.get(CameraCharacteristics.CONTROL_AWB_LOCK_AVAILABLE);
        if (Boolean.TRUE.equals(awbLockAvailable)) builder.set(CaptureRequest.CONTROL_AWB_LOCK, true);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            int[] modes=characteristics.get(CameraCharacteristics.DISTORTION_CORRECTION_AVAILABLE_MODES);
            if (contains(modes,CaptureRequest.DISTORTION_CORRECTION_MODE_OFF)) builder.set(CaptureRequest.DISTORTION_CORRECTION_MODE,CaptureRequest.DISTORTION_CORRECTION_MODE_OFF);
            else if (modes!=null && modes.length>0) throw new IllegalStateException("Calibration requires distortion correction OFF.");
        }
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
            int[] modes=characteristics.get(CameraCharacteristics.SCALER_AVAILABLE_ROTATE_AND_CROP_MODES);
            if (contains(modes,CaptureRequest.SCALER_ROTATE_AND_CROP_NONE)) builder.set(CaptureRequest.SCALER_ROTATE_AND_CROP,CaptureRequest.SCALER_ROTATE_AND_CROP_NONE);
        }
        options.put("requestedExposureTimeNs", requestedExposure);
        options.put("requestedIso", requestedIso);
        options.put("requestedFocusDistanceDiopters", requestedFocus);
        options.put("selectedExposureTimeNs", exposure);
        options.put("selectedIso", iso);
        options.put("selectedFocusDistanceDiopters", focus);
    }

    private void pairStillResult(String requestId, TotalCaptureResult result) {
        if (!requestId.equals(pendingStillRequestId)) return;
        Long timestamp = result.get(CaptureResult.SENSOR_TIMESTAMP);
        if (timestamp == null) { failPendingStill(requestId, "CaptureResult did not provide SENSOR_TIMESTAMP."); return; }
        try {
            StillCapturePairer.Pair<byte[], JSONObject> pair = stillCapturePairer.addResult(timestamp, captureSettings(result));
            if (pair != null) completeStillPair(pair);
        } catch (Exception error) { failPendingStill(requestId, error.getMessage()); }
    }

    private void completeStillPair(StillCapturePairer.Pair<byte[], JSONObject> pair) {
        byte[] bytes = pair.image;
        JSONObject settings = pair.result;
        long timestamp = pair.timestampNs;
        String requestId = pendingStillRequestId;
        String captureId = pendingStillCaptureId;
        JSONObject options = pendingStillOptions;
        pendingStillStrict = false;
        pendingStillWriting = true;
        final int width = stillSize == null ? stillReader.getWidth() : stillSize.getWidth();
        final int height = stillSize == null ? stillReader.getHeight() : stillSize.getHeight();
        put(settings, "sensorTimestampNs", timestamp);
        put(settings, "stillRequestId", requestId);
        put(settings, "requestedStill", options);
        // Keep the JPEG-only session for the whole bracket; profile restoration
        // explicitly returns to preview after the last persisted still.
        stillIoExecutor.execute(() -> {
            try {
                File file = drillStorage.outputFile(captureId + ".jpg");
                if (!file.createNewFile()) throw new java.io.IOException("Capture file already exists: " + file.getName());
                try (FileOutputStream output = new FileOutputStream(file)) { output.write(bytes); }
                mediaFiles.put(file.getName(), file);
                JSONObject detail = event("still-captured", requestId);
                put(detail, "url", "https://appassets.androidplatform.net/native-media/" + file.getName());
                put(detail, "sourceName", file.getName());
                put(detail, "bytes", file.length());
                put(detail, "mimeType", "image/jpeg");
                put(detail, "source", "camera2-full-resolution-jpeg");
                put(detail, "width", width);
                put(detail, "height", height);
                put(detail, "imageTimestampNs", timestamp);
                put(detail, "appliedSettings", settings);
                postCamera(() -> finishStillWrite(requestId, detail));
            } catch (Exception error) {
                JSONObject failure = error(requestId, "Could not persist paired calibration still: " + error.getMessage());
                postCamera(() -> finishStillWrite(requestId, failure));
            }
        });
    }

    private void finishStillWrite(String requestId, JSONObject detail) {
        // Serialize pending-state release before publishing the event: JS may immediately
        // submit the next still or close the camera in response to this event.
        if (requestId.equals(pendingStillRequestId)) {
            pendingStillWriting = false;
            stillCapturePairer.clear();
            pendingStillRequestId = "";
            pendingStillCaptureId = "";
            pendingStillOptions = null;
        }
        emit(detail);
    }

    private void failPendingStill(String requestId, String message) {
        if (requestId == null || !requestId.equals(pendingStillRequestId)) return;
        boolean restorePreview = pendingStillStrict;
        pendingStillStrict = false;
        stillCapturePairer.clear();
        pendingStillRequestId = "";
        pendingStillCaptureId = "";
        pendingStillOptions = null;
        emit(error(requestId, message));
        if (restorePreview && camera != null && cameraRequested) createPreviewSession("");
    }

    private void capturePreviewStill(String requestId, String captureId) {
        activity.runOnUiThread(() -> {
            try {
                int width = Math.max(1, preview.getWidth());
                int height = Math.max(1, preview.getHeight());
                Bitmap bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888);
                PixelCopy.request(previewView, bitmap, result -> {
                    if (result != PixelCopy.SUCCESS) {
                        bitmap.recycle();
                        emit(error(requestId, "Could not copy the native preview frame (PixelCopy " + result + ")."));
                        return;
                    }
                    try {
                        File file = drillStorage.outputFile(safeName(captureId) + ".jpg");
                        try (FileOutputStream output = new FileOutputStream(file)) { bitmap.compress(Bitmap.CompressFormat.JPEG, 94, output); }
                        mediaFiles.put(file.getName(), file);
                        JSONObject detail = event("still-captured", requestId);
                        put(detail, "url", "https://appassets.androidplatform.net/native-media/" + file.getName());
                        put(detail, "bytes", file.length());
                        put(detail, "mimeType", "image/jpeg");
                        put(detail, "source", "preview-pixel-copy");
                        put(detail, "width", width);
                        put(detail, "height", height);
                        put(detail, "appliedSettings", lastAppliedSettings);
                        emit(detail);
                    } catch (Exception error) { emit(error(requestId, error.getMessage())); }
                    finally { bitmap.recycle(); }
                }, new Handler(Looper.getMainLooper()));
            } catch (Exception error) { emit(error(requestId, error.getMessage())); }
        });
    }

    private void saveFullResolutionStill(ImageReader reader) {
        Image image = null;
        try {
            image = reader.acquireNextImage();
            if (image == null || pendingStillRequestId.isEmpty()) return;
            ByteBuffer buffer = image.getPlanes()[0].getBuffer();
            byte[] bytes = new byte[buffer.remaining()];
            buffer.get(bytes);
            StillCapturePairer.Pair<byte[], JSONObject> pair = stillCapturePairer.addImage(image.getTimestamp(), bytes);
            if (pair != null) completeStillPair(pair);
            if (stillCapturePairer.pendingCount() > 2) failPendingStill(pendingStillRequestId, "Received unmatched JPEG buffers beyond the bounded still queue.");
        } catch (Exception error) {
            if (!pendingStillRequestId.isEmpty()) failPendingStill(pendingStillRequestId, error.getMessage());
        } finally {
            if (image != null) image.close();
        }
    }

    private void consumeAnalysisFrame(ImageReader reader) {
        Image image = null;
        try {
            image = reader.acquireLatestImage();
            if (image == null || !recording) return;
            if (losslessYuvOutput != null) writeLosslessYuvFrame(image);
            Image.Plane plane = image.getPlanes()[0];
            ByteBuffer buffer = plane.getBuffer();
            int width = image.getWidth();
            int height = image.getHeight();
            int rowStride = plane.getRowStride();
            int pixelStride = plane.getPixelStride();
            int[] histogram = new int[256];
            long total = 0;
            int samples = 0;
            int clipped = 0;
            int bright = 0;
            final int step = 8;
            for (int y = 0; y < height; y += step) {
                int row = y * rowStride;
                for (int x = 0; x < width; x += step) {
                    int index = row + x * pixelStride;
                    if (index >= buffer.limit()) break;
                    int value = buffer.get(index) & 0xff;
                    histogram[value] += 1;
                    total += value;
                    samples += 1;
                    if (value >= 250) clipped += 1;
                    if (value >= 235) bright += 1;
                }
            }
            JSONArray diagnostic = new JSONArray();
            add(diagnostic, image.getTimestamp());
            add(diagnostic, SystemClock.elapsedRealtimeNanos());
            add(diagnostic, width);
            add(diagnostic, height);
            add(diagnostic, samples);
            add(diagnostic, samples == 0 ? null : (double) total / samples);
            add(diagnostic, histogramPercentile(histogram, samples, .95));
            add(diagnostic, histogramPercentile(histogram, samples, .99));
            add(diagnostic, samples == 0 ? null : (double) clipped / samples);
            add(diagnostic, samples == 0 ? null : (double) bright / samples);
            synchronized (analysisFrameDiagnostics) {
                if (analysisFrameDiagnostics.size() < 10_000) analysisFrameDiagnostics.add(diagnostic);
                else droppedAnalysisFrames += 1;
            }
        } catch (Exception ignored) {
            synchronized (analysisFrameDiagnostics) { droppedAnalysisFrames += 1; }
        } finally {
            if (image != null) image.close();
        }
    }

    private void writeLosslessYuvFrame(Image image) {
        try {
            losslessYuvOutput.writeLong(image.getTimestamp());
            losslessYuvOutput.writeInt(image.getPlanes().length);
            for (Image.Plane plane : image.getPlanes()) {
                ByteBuffer source = plane.getBuffer().duplicate();
                byte[] bytes = new byte[source.remaining()];
                source.get(bytes);
                losslessYuvOutput.writeInt(plane.getRowStride());
                losslessYuvOutput.writeInt(plane.getPixelStride());
                losslessYuvOutput.writeInt(bytes.length);
                losslessYuvOutput.write(bytes);
            }
            losslessYuvFrames += 1;
        } catch (Exception error) {
            losslessYuvError = error.getMessage() == null ? error.getClass().getSimpleName() : error.getMessage();
            try { losslessYuvOutput.close(); } catch (Exception ignored) {}
            losslessYuvOutput = null;
        }
    }

    private JSONObject finishLosslessYuvCapture() {
        JSONObject result = new JSONObject();
        try {
            if (losslessYuvOutput != null) {
                losslessYuvOutput.close();
                losslessYuvOutput = null;
            }
            if (losslessYuvFile != null && losslessYuvFrames > 0) {
                mediaFiles.put(losslessYuvFile.getName(), losslessYuvFile);
                put(result, "sourceName", losslessYuvFile.getName());
                put(result, "frames", losslessYuvFrames);
                put(result, "bytes", losslessYuvFile.length());
                put(result, "format", "YUV_420_888-lossless-zlib");
                put(result, "error", losslessYuvError.isEmpty() ? null : losslessYuvError);
            } else if (losslessYuvRequested) {
                put(result, "error", losslessYuvError.isEmpty() ? "No YUV frames were saved." : losslessYuvError);
                if (losslessYuvFile != null) losslessYuvFile.delete();
            }
        } catch (Exception error) {
            put(result, "error", error.getMessage());
        }
        losslessYuvFile = null;
        losslessYuvFrames = 0;
        losslessYuvRequested = false;
        return result;
    }

    private static Integer histogramPercentile(int[] histogram, int samples, double fraction) {
        if (samples <= 0) return null;
        int target = Math.max(1, (int) Math.ceil(samples * fraction));
        int cumulative = 0;
        for (int value = 0; value < histogram.length; value += 1) {
            cumulative += histogram[value];
            if (cumulative >= target) return value;
        }
        return 255;
    }

    private void startPcmAudio(String captureId) throws Exception {
        File wav = drillStorage.outputFile(safeName(captureId) + ".wav");
        File metadata = drillStorage.outputFile(safeName(captureId) + "-audio.json");
        NativePcmRecorder next = new NativePcmRecorder();
        next.start(wav, metadata);
        pcmRecorder = next;
        pcmAudioFile = wav;
        pcmMetadataFile = metadata;
    }

    void startStandaloneAudio(String requestId, String captureId) {
        activity.runOnUiThread(() -> {
            if (hasMicrophonePermission()) {
                postCamera(() -> startStandaloneAudioNow(requestId, captureId));
            } else {
                pendingAudioRequestId = requestId;
                pendingAudioCaptureId = captureId;
                activity.requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, PERMISSION_REQUEST);
            }
        });
    }

    private void startStandaloneAudioNow(String requestId, String captureId) {
        try {
            if (!hasMicrophonePermission()) throw new IllegalStateException("Microphone permission is required for audio capture.");
            if (pcmRecorder != null) throw new IllegalStateException("A microphone recording is already active.");
            startPcmAudio(captureId);
            emit(event("standalone-audio-started", requestId));
        } catch (Exception error) { emit(error(requestId, error.getMessage())); }
    }

    void stopStandaloneAudio(String requestId) {
        postCamera(() -> {
            JSONObject detail = event("standalone-audio-stopped", requestId);
            put(detail, "pcmAudio", stopPcmAudio());
            emit(detail);
        });
    }

    private JSONObject stopPcmAudio() {
        NativePcmRecorder active = pcmRecorder;
        if (active == null) return null;
        JSONObject metadata = active.stop();
        metadata.remove("audioLevels");
        if (pcmAudioFile != null && pcmAudioFile.isFile()) {
            mediaFiles.put(pcmAudioFile.getName(), pcmAudioFile);
            put(metadata, "wavBytes", pcmAudioFile.length());
            put(metadata, "wavSourceName", pcmAudioFile.getName());
        }
        if (pcmMetadataFile != null && pcmMetadataFile.isFile()) {
            mediaFiles.put(pcmMetadataFile.getName(), pcmMetadataFile);
            put(metadata, "metadataBytes", pcmMetadataFile.length());
            put(metadata, "metadataSourceName", pcmMetadataFile.getName());
        }
        pcmRecorder = null;
        pcmAudioFile = null;
        pcmMetadataFile = null;
        return metadata;
    }

    void stop(String requestId) {
        postCamera(() -> stopNow(requestId));
    }

    private void stopNow(String requestId) {
        if (recording) stopRecordingNow("");
        String pendingStart = startRequestId;
        boolean starting = cameraRequested && (camera == null || !pendingPreviewRequestId.isEmpty());
        cameraRequested = false;
        startRequestId = "";
        pendingPermissionRequestId = "";
        closeCamera(true);
        if (starting && !pendingStart.isEmpty()) emit(error(pendingStart, "Native camera opening was canceled."));
        emit(event("camera-stopped", requestId));
    }

    void onHostPause() {
        postCamera(this::onHostPauseNow);
    }

    private void onHostPauseNow() {
        if (camera == null && !recording) {
            if (pcmRecorder != null) {
                JSONObject detail = event("standalone-audio-interrupted", "");
                put(detail, "pcmAudio", stopPcmAudio());
                emit(detail);
            }
            return;
        }
        onCameraInterrupted("camera-suspended");
    }

    private void attachVideoFile(JSONObject detail) {
        if (recordingFile == null || !recordingFile.isFile()) return;
        mediaFiles.put(recordingFile.getName(), recordingFile);
        put(detail, "sourceName", recordingFile.getName());
        put(detail, "url", "https://appassets.androidplatform.net/native-media/" + recordingFile.getName());
        put(detail, "bytes", recordingFile.length());
        put(detail, "mimeType", "video/mp4");
    }

    private void onCameraInterrupted(String type) {
        JSONObject detail = event(type, "");
        put(detail, "cameraId", activeCameraId);
        put(detail, "recordingInterrupted", recording);
        if (recording) {
            try { if (session != null) session.stopRepeating(); } catch (Exception ignored) {}
            try {
                recorder.stop();
                attachVideoFile(detail);
            } catch (Exception error) {
                if (recordingFile != null) recordingFile.delete();
                put(detail, "recordingError", error.getMessage());
            }
            put(detail, "pcmAudio", stopPcmAudio());
        }
        cameraRequested = false;
        startRequestId = "";
        closeCamera(true);
        emit(detail);
    }

    String stateJson() {
        JSONObject state = new JSONObject();
        put(state, "cameraRequested", cameraRequested);
        put(state, "cameraOpen", camera != null);
        put(state, "recording", recording);
        put(state, "audioEnabled", captureAudio);
        put(state, "cameraId", activeCameraId);
        put(state, "profile", activeProfileName());
        put(state, "trackingExposureTimeNs", trackingExposureTimeNs);
        put(state, "sweepConfiguration", sweepProfileActive ? sweepConfigurationJson() : null);
        put(state, "analysisSize", analysisSize == null ? null : sizeJson(analysisSize));
        put(state, "pcmRecording", pcmRecorder != null && pcmRecorder.isRunning());
        NativePcmRecorder activeAudio = pcmRecorder;
        put(state, "pcmHealth", activeAudio == null ? null : activeAudio.health());
        put(state, "appliedSettings", lastAppliedSettings);
        return state.toString();
    }

    String drainFrameMetadata() {
        JSONObject root = new JSONObject();
        JSONArray frames = new JSONArray();
        synchronized (frameMetadata) {
            for (JSONArray frame : frameMetadata) frames.put(frame);
            frameMetadata.clear();
            put(root, "droppedFrames", droppedFrameMetadata);
            droppedFrameMetadata = 0;
        }
        put(root, "frames", frames);
        put(root, "captureResultSamplingStride", metadataSamplingStride);
        put(root, "layout", new JSONArray(Arrays.asList("sensorTimestampNs", "receivedElapsedRealtimeNs", "receivedEpochMs", "frameNumber", "exposureTimeNs", "iso", "frameDurationNs", "rollingShutterSkewNs", "focusDistanceDiopters", "focalLengthMm", "aperture", "aeState", "awbState", "afState", "cropLeft", "cropTop", "cropRight", "cropBottom", "redGain", "greenEvenGain", "greenOddGain", "blueGain", "videoStabilizationMode", "opticalStabilizationMode", "distortionCorrectionMode", "rotateAndCrop", "zoomRatio", "activePhysicalCameraId", "edgeMode", "noiseReductionMode", "aeLock", "awbLock")));
        JSONArray analysisFrames = new JSONArray();
        synchronized (analysisFrameDiagnostics) {
            for (JSONArray frame : analysisFrameDiagnostics) analysisFrames.put(frame);
            analysisFrameDiagnostics.clear();
            put(root, "droppedAnalysisFrames", droppedAnalysisFrames);
            droppedAnalysisFrames = 0;
        }
        put(root, "analysisFrames", analysisFrames);
        put(root, "analysisLayout", new JSONArray(Arrays.asList("sensorTimestampNs", "receivedElapsedRealtimeNs", "width", "height", "sampleCount", "meanY", "p95Y", "p99Y", "clippedFraction", "brightFraction")));
        return root.toString();
    }

    File mediaFile(String name) {
        if (name == null || name.contains("/") || name.contains("..")) return null;
        File file = mediaFiles.get(name);
        if (file == null || !file.isFile()) {
            File candidate = drillStorage.outputFile(name);
            if (!candidate.isFile()) candidate = drillStorage.findRecording(name);
            if (candidate != null && candidate.isFile()) {
                file = candidate;
                mediaFiles.put(name, candidate);
            }
        }
        return file != null && file.isFile() ? file : null;
    }

    String captureStorageJson() {
        long bytes = 0;
        int files = 0;
        File[] stored = captureDirectory.listFiles(File::isFile);
        if (stored != null) {
            files = stored.length;
            for (File file : stored) bytes += Math.max(0, file.length());
        }
        JSONObject state = new JSONObject();
        put(state, "directory", "internal-app-storage");
        put(state, "files", files);
        put(state, "bytes", bytes);
        put(state, "availableBytes", captureDirectory.getUsableSpace());
        return state.toString();
    }

    String liveAudioStateJson() {
        NativePcmRecorder active = pcmRecorder;
        return active == null ? "{\"running\":false}" : active.liveStateJson().toString();
    }

    String storeDeveloperText(String filename, String content) {
        return writeDeveloperText(filename, content, false);
    }

    String appendDeveloperText(String filename, String content) {
        return writeDeveloperText(filename, content, true);
    }

    private String writeDeveloperText(String filename, String content, boolean append) {
        String safe = safeName(filename == null ? "developer-artifact.json" : filename);
        File file = drillStorage.outputFile(safe);
        try (FileOutputStream output = new FileOutputStream(file, append)) {
            output.write((content == null ? "" : content).getBytes(java.nio.charset.StandardCharsets.UTF_8));
            mediaFiles.put(file.getName(), file);
            JSONObject result = new JSONObject();
            put(result, "sourceName", file.getName());
            put(result, "bytes", file.length());
            return result.toString();
        } catch (Exception error) {
            JSONObject result = new JSONObject();
            put(result, "error", error.getMessage());
            return result.toString();
        }
    }

    void indexVideoTimestamps(String requestId, String sourceName, String filename, String frameResultsName, String alignmentName) {
        stillIoExecutor.execute(() -> {
            File video = mediaFile(sourceName);
            File index = drillStorage.outputFile(safeName(filename));
            File alignment = drillStorage.outputFile(safeName(alignmentName));
            MediaExtractor extractor = new MediaExtractor();
            try {
                if (video == null) throw new IllegalStateException("Recording file is unavailable.");
                extractor.setDataSource(video.getAbsolutePath());
                int track = 0;
                while (track < extractor.getTrackCount() && !extractor.getTrackFormat(track)
                        .getString(MediaFormat.KEY_MIME).startsWith("video/")) track++;
                if (track == extractor.getTrackCount()) throw new IllegalStateException("Recording contains no video track.");
                extractor.selectTrack(track);
                long count = 0;
                long matched = 0;
                long lastSensorNs = 0;
                long lastPresentationUs = 0;
                boolean spacingMatches = true;
                try (CameraFrameTimestamps cameraTimes = new CameraFrameTimestamps(mediaFile(frameResultsName));
                     BufferedWriter writer = new BufferedWriter(new FileWriter(index));
                     BufferedWriter mapping = new BufferedWriter(new FileWriter(alignment))) {
                    writer.write("sample_index,presentation_time_us\n");
                    mapping.write("sample_index,camera_result_index,sensor_timestamp_ns\n");
                    for (long timeUs = extractor.getSampleTime(); timeUs >= 0; timeUs = extractor.getSampleTime()) {
                        writer.write(count + "," + timeUs + "\n");
                        Long sensorNs = spacingMatches ? cameraTimes.next() : null;
                        if (sensorNs != null) {
                            // The MP4 starts at a relative time. Check every
                            // interval before accepting an ordinal association.
                            long sensorDeltaNs = sensorNs - lastSensorNs;
                            long presentationDeltaNs = (timeUs - lastPresentationUs) * 1000;
                            spacingMatches = count == 0 || (sensorDeltaNs > 0 && presentationDeltaNs > 0
                                    && Math.abs(sensorDeltaNs - presentationDeltaNs) <= 250_000);
                            if (spacingMatches) {
                                mapping.write(count + "," + matched++ + "," + sensorNs + "\n");
                                lastSensorNs = sensorNs;
                                lastPresentationUs = timeUs;
                            }
                        }
                        count++;
                        if (!extractor.advance()) break;
                    }
                }
                mediaFiles.put(index.getName(), index);
                JSONObject detail = event("video-timestamps-indexed", requestId);
                put(detail, "sourceName", index.getName());
                put(detail, "sampleCount", count);
                if (spacingMatches && matched > 0) {
                    mediaFiles.put(alignment.getName(), alignment);
                    put(detail, "alignmentSourceName", alignment.getName());
                } else {
                    alignment.delete();
                    matched = 0;
                }
                put(detail, "matchedSamples", matched);
                put(detail, "firstSampleAssumedToMatchFirstCameraResult", matched > 0);
                put(detail, "maximumIntervalErrorNs", 250_000);
                emit(detail);
            } catch (Exception failure) {
                index.delete();
                alignment.delete();
                emit(error(requestId, "Could not index MP4 timestamps: " + failure.getMessage()));
            } finally { extractor.release(); }
        });
    }

    private static final class CameraFrameTimestamps implements AutoCloseable {
        private final BufferedReader reader;
        private JSONArray frames = new JSONArray();
        private int index;
        private boolean exhausted;

        CameraFrameTimestamps(File file) throws Exception {
            reader = file == null ? null : new BufferedReader(new FileReader(file));
        }

        Long next() throws Exception {
            if (reader == null || exhausted) return null;
            while (index >= frames.length()) {
                String line = reader.readLine();
                if (line == null) return null;
                JSONObject batch = new JSONObject(line);
                if (batch.optLong("droppedFrames") > 0) {
                    exhausted = true;
                    return null;
                }
                frames = batch.getJSONArray("frames");
                index = 0;
            }
            JSONArray frame = frames.getJSONArray(index++);
            if (frame.isNull(0)) {
                exhausted = true;
                return null;
            }
            return frame.getLong(0);
        }

        @Override public void close() throws java.io.IOException {
            if (reader != null) reader.close();
        }
    }

    String clearStoredMedia() {
        int deleted = 0;
        long bytes = 0;
        File active = recording ? recordingFile : null;
        File[] stored = captureDirectory.listFiles(File::isFile);
        if (stored != null) for (File file : stored) {
            if (isActiveRecordingFile(file)) continue;
            if (file.getName().startsWith("drill-run-")) continue;
            long length = Math.max(0, file.length());
            if (file.delete()) {
                mediaFiles.remove(file.getName());
                deleted += 1;
                bytes += length;
            }
        }
        JSONObject result = new JSONObject();
        put(result, "deletedFiles", deleted);
        put(result, "deletedBytes", bytes);
        put(result, "recordingPreserved", active != null);
        return result.toString();
    }

    boolean deleteStoredMedia(String name) {
        File file = mediaFile(name);
        if (file == null || isActiveRecordingFile(file)) return false;
        boolean deleted = file.delete();
        if (deleted) mediaFiles.remove(file.getName());
        return deleted;
    }

    String sha256StoredMedia(String name) {
        File file = mediaFile(name);
        if (file == null) return null;
        try (InputStream input = new FileInputStream(file)) {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            byte[] buffer = new byte[1 << 16];
            int count;
            while ((count = input.read(buffer)) >= 0) {
                if (count > 0) digest.update(buffer, 0, count);
            }
            StringBuilder hex = new StringBuilder(64);
            for (byte value : digest.digest()) hex.append(String.format(java.util.Locale.ROOT, "%02x", value & 0xff));
            return hex.toString();
        } catch (Exception error) {
            return null;
        }
    }

    void setViewport(double left, double top, double width, double height) {
        activity.runOnUiThread(() -> {
            int viewWidth = Math.max(1, webView.getWidth());
            int viewHeight = Math.max(1, webView.getHeight());
            int pixelLeft = webView.getLeft() + (int) Math.round(left * viewWidth);
            int pixelTop = webView.getTop() + (int) Math.round(top * viewHeight);
            int pixelWidth = Math.max(1, (int) Math.round(width * viewWidth));
            int pixelHeight = Math.max(1, (int) Math.round(height * viewHeight));
            if (pixelLeft == viewportLeft && pixelTop == viewportTop && pixelWidth == viewportWidth && pixelHeight == viewportHeight) return;
            boolean resized = pixelWidth != viewportWidth || pixelHeight != viewportHeight;
            viewportLeft = pixelLeft;
            viewportTop = pixelTop;
            viewportWidth = pixelWidth;
            viewportHeight = pixelHeight;
            preview.showAt(pixelLeft, pixelTop, pixelWidth, pixelHeight, resized);
            if (resized) updatePreviewLayout();
        });
    }

    void setOverlay(String dataUrl) {
        preview.setGuide(dataUrl);
    }

    private final CameraCaptureSession.CaptureCallback captureCallback = new CameraCaptureSession.CaptureCallback() {
        @Override public void onCaptureSequenceCompleted(CameraCaptureSession completedSession, int sequenceId, long frameNumber) {
            if (completedSession == session && sequenceId == recordingSequenceId) finishRecordingDrain(true);
        }

        @Override public void onCaptureSequenceAborted(CameraCaptureSession abortedSession, int sequenceId) {
            if (abortedSession == session && sequenceId == recordingSequenceId) finishRecordingDrain(false);
        }

        @Override public void onCaptureCompleted(CameraCaptureSession session, CaptureRequest request, TotalCaptureResult result) {
            lastFocusDistance = result.get(CaptureResult.LENS_FOCUS_DISTANCE);
            lastExposureTimeNs = result.get(CaptureResult.SENSOR_EXPOSURE_TIME);
            lastIso = result.get(CaptureResult.SENSOR_SENSITIVITY);
            boolean recordingRequest=activeRecordingRequestTag.equals(request.getTag());
            long highSpeedIndex = highSpeedRecordingActive&&recordingRequest ? highSpeedCaptureCallbackCount++ : 0;
            // JSON construction and retained metadata at 240 callbacks/s can delay
            // the camera handler. Sample the settings summary at 8 Hz.
            if (!highSpeedRecordingActive || highSpeedIndex % 30 == 0) lastAppliedSettings = captureSettings(result);
            if (!pendingPreviewRequestId.isEmpty()) {
                String requestId = pendingPreviewRequestId;
                pendingPreviewRequestId = "";
                JSONObject detail = event("camera-started", requestId);
                put(detail, "cameraId", activeCameraId);
                put(detail, "width", previewSize.getWidth());
                put(detail, "height", previewSize.getHeight());
                put(detail, "frameRate", recordingFrameRate);
                put(detail, "audioEnabled", captureAudio);
                put(detail, "focalLengthMm", result.get(CaptureResult.LENS_FOCAL_LENGTH));
                put(detail, "stillWidth", stillSize == null ? null : stillSize.getWidth());
                put(detail, "stillHeight", stillSize == null ? null : stillSize.getHeight());
                put(detail, "appliedSettings", lastAppliedSettings);
                emit(detail);
            }
            if (!pendingProfileRequestId.isEmpty()) {
                String requestId = pendingProfileRequestId;
                pendingProfileRequestId = "";
                JSONObject detail = event("camera-profile-applied", requestId);
                put(detail, "profile", activeProfileName());
                put(detail, "appliedSettings", lastAppliedSettings);
                emit(detail);
            }
            if (recordingRequest && !pendingMonitorExposureRequestId.isEmpty()
                    && lastExposureTimeNs != null && lastIso != null
                    && Math.abs(lastExposureTimeNs - sweepExposureTimeNs) <= Math.max(50_000L, sweepExposureTimeNs / 20)
                    && Math.abs(lastIso - sweepIso) <= Math.max(5, sweepIso / 20)) {
                String requestId = pendingMonitorExposureRequestId;
                pendingMonitorExposureRequestId = "";
                lastAppliedSettings = captureSettings(result);
                JSONObject detail = event("monitor-exposure-applied", requestId);
                put(detail, "appliedSettings", lastAppliedSettings);
                emit(detail);
            }
            if (!recording||!recordingRequest) return;
            if (highSpeedRecordingActive && highSpeedIndex % metadataSamplingStride != 0) return;
            JSONArray frame = new JSONArray();
            add(frame, result.get(CaptureResult.SENSOR_TIMESTAMP));
            add(frame, SystemClock.elapsedRealtimeNanos());
            add(frame, System.currentTimeMillis());
            add(frame, result.getFrameNumber());
            add(frame, result.get(CaptureResult.SENSOR_EXPOSURE_TIME));
            add(frame, result.get(CaptureResult.SENSOR_SENSITIVITY));
            add(frame, result.get(CaptureResult.SENSOR_FRAME_DURATION));
            add(frame, result.get(CaptureResult.SENSOR_ROLLING_SHUTTER_SKEW));
            add(frame, result.get(CaptureResult.LENS_FOCUS_DISTANCE));
            add(frame, result.get(CaptureResult.LENS_FOCAL_LENGTH));
            add(frame, result.get(CaptureResult.LENS_APERTURE));
            add(frame, result.get(CaptureResult.CONTROL_AE_STATE));
            add(frame, result.get(CaptureResult.CONTROL_AWB_STATE));
            add(frame, result.get(CaptureResult.CONTROL_AF_STATE));
            Rect crop = result.get(CaptureResult.SCALER_CROP_REGION);
            add(frame, crop == null ? null : crop.left); add(frame, crop == null ? null : crop.top); add(frame, crop == null ? null : crop.right); add(frame, crop == null ? null : crop.bottom);
            RggbChannelVector gains = result.get(CaptureResult.COLOR_CORRECTION_GAINS);
            add(frame, gains == null ? null : gains.getRed()); add(frame, gains == null ? null : gains.getGreenEven()); add(frame, gains == null ? null : gains.getGreenOdd()); add(frame, gains == null ? null : gains.getBlue());
            add(frame, result.get(CaptureResult.CONTROL_VIDEO_STABILIZATION_MODE));
            add(frame, result.get(CaptureResult.LENS_OPTICAL_STABILIZATION_MODE));
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) add(frame, result.get(CaptureResult.DISTORTION_CORRECTION_MODE)); else add(frame, null);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) add(frame, result.get(CaptureResult.SCALER_ROTATE_AND_CROP)); else add(frame, null);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) add(frame, result.get(CaptureResult.CONTROL_ZOOM_RATIO)); else add(frame, null);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) add(frame, result.get(CaptureResult.LOGICAL_MULTI_CAMERA_ACTIVE_PHYSICAL_ID)); else add(frame, null);
            add(frame, result.get(CaptureResult.EDGE_MODE));
            add(frame, result.get(CaptureResult.NOISE_REDUCTION_MODE));
            add(frame, result.get(CaptureResult.CONTROL_AE_LOCK));
            add(frame, result.get(CaptureResult.CONTROL_AWB_LOCK));
            synchronized (frameMetadata) { if (frameMetadata.size() < 10_000) frameMetadata.add(frame); else droppedFrameMetadata += 1; }
        }
    };

    void setCalibrationProfile(String requestId, boolean enabled) {
        setCalibrationProfile(requestId, enabled, 0);
    }

    private void setCalibrationProfile(String requestId, boolean enabled, int attempts) {
        postCamera(() -> {
            // A canceled/failed still may already be rebuilding preview. Wait for
            // that serialized transition instead of racing its onConfigured callback.
            if (camera != null && cameraRequested && session == null && !recording && attempts < 160) {
                cameraHandler.postDelayed(() -> setCalibrationProfile(requestId, enabled, attempts + 1), 50L);
                return;
            }
            if (camera == null || session == null || recording) {
                emit(error(requestId, recording ? "Calibration camera locking is unavailable while recording." : "Native camera is not ready."));
                return;
            }
            try {
                calibrationProfileActive = enabled;
                if (enabled) trackingProfileActive = false;
                if (calibrationStillSessionActive) {
                    pendingProfileRequestId = requestId;
                    createPreviewSession("");
                    return;
                }
                CaptureRequest.Builder builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                builder.addTarget(previewSurface);
                configureShotAnalysis(builder, enabled);
                pendingProfileRequestId = requestId;
                session.setRepeatingRequest(builder.build(), captureCallback, cameraHandler);
            } catch (Exception error) {
                pendingProfileRequestId = "";
                emit(error(requestId, error.getMessage()));
            }
        });
    }

    void setTrackingProfile(String requestId, boolean enabled, long exposureTimeNs) {
        postCamera(() -> {
            if (camera == null || session == null || recording) {
                emit(error(requestId, recording ? "Tracking camera locking is unavailable while recording." : "Native camera is not ready."));
                return;
            }
            try {
                trackingProfileActive = enabled;
                trackingExposureTimeNs = Math.max(200_000L, Math.min(20_000_000L, exposureTimeNs));
                if (enabled) calibrationProfileActive = false;
                CaptureRequest.Builder builder = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                builder.addTarget(previewSurface);
                configureShotAnalysis(builder, calibrationProfileActive);
                pendingProfileRequestId = requestId;
                session.setRepeatingRequest(builder.build(), captureCallback, cameraHandler);
            } catch (Exception error) {
                pendingProfileRequestId = "";
                emit(error(requestId, error.getMessage()));
            }
        });
    }

    String configureSweep(String configurationJson) {
        JSONObject result = new JSONObject();
        if (cameraRequested || camera != null || recording) {
            put(result, "error", "Stop the native camera before changing sweep configuration.");
            return result.toString();
        }
        try {
            JSONObject configuration = new JSONObject(configurationJson == null ? "{}" : configurationJson);
            sweepProfileActive = configuration.optBoolean("enabled", true);
            sweepHighSpeed = sweepProfileActive && configuration.optBoolean("highSpeed", false);
            sweepManual = sweepProfileActive && configuration.optBoolean("manual", false);
            sweepLockWhiteBalance = configuration.optBoolean("lockWhiteBalance", true);
            sweepAllFrameResults = sweepProfileActive && configuration.optBoolean("allFrameResults", false);
            sweepLosslessYuv = sweepProfileActive && configuration.optBoolean("losslessYuv", false);
            sweepWidth = Math.max(176, configuration.optInt("width", 3840));
            sweepHeight = Math.max(144, configuration.optInt("height", 2160));
            sweepFrameRate = Math.max(1, configuration.optInt("fps", sweepHighSpeed ? 120 : 30));
            sweepAeCompensation = configuration.has("aeCompensation") && !configuration.isNull("aeCompensation")
                    ? configuration.getInt("aeCompensation") : null;
            sweepExposureTimeNs = configuration.has("exposureTimeUs") && !configuration.isNull("exposureTimeUs")
                    ? Math.max(1L, configuration.getLong("exposureTimeUs")) * 1_000L : null;
            sweepIso = configuration.has("iso") && !configuration.isNull("iso")
                    ? Math.max(1, configuration.getInt("iso")) : null;
            sweepFocusDistance = configuration.has("focusDistanceDiopters") && !configuration.isNull("focusDistanceDiopters")
                    ? (float)Math.max(0,configuration.getDouble("focusDistanceDiopters")) : null;
            put(result, "ok", true);
            put(result, "configuration", sweepConfigurationJson());
        } catch (Exception error) {
            put(result, "error", error.getMessage());
        }
        return result.toString();
    }

    private JSONObject sweepConfigurationJson() {
        JSONObject configuration = new JSONObject();
        put(configuration, "enabled", sweepProfileActive);
        put(configuration, "highSpeed", sweepHighSpeed);
        put(configuration, "manual", sweepManual);
        put(configuration, "lockWhiteBalance", sweepLockWhiteBalance);
        put(configuration, "allFrameResults", sweepAllFrameResults);
        put(configuration, "losslessYuv", sweepLosslessYuv);
        put(configuration, "width", sweepWidth);
        put(configuration, "height", sweepHeight);
        put(configuration, "fps", sweepFrameRate);
        put(configuration, "aeCompensation", sweepAeCompensation);
        put(configuration, "exposureTimeNs", sweepExposureTimeNs);
        put(configuration, "iso", sweepIso);
        put(configuration, "focusDistanceDiopters", sweepFocusDistance);
        return configuration;
    }

    private void configureShotAnalysis(CaptureRequest.Builder builder, boolean lockCalibration) {
        builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO);
        builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON);
        builder.set(CaptureRequest.CONTROL_AWB_MODE, CaptureRequest.CONTROL_AWB_MODE_AUTO);
        try {
            CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
            boolean manualSweep = sweepProfileActive && sweepManual && sweepExposureTimeNs != null && sweepIso != null;
            boolean manualTracking = !manualSweep && trackingProfileActive && lastExposureTimeNs != null && lastIso != null
                    && contains(characteristics.get(CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES), CameraCharacteristics.REQUEST_AVAILABLE_CAPABILITIES_MANUAL_SENSOR)
                    && contains(characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_MODES), CaptureRequest.CONTROL_AE_MODE_OFF);
            if (manualSweep) {
                Range<Long> exposureRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE);
                Range<Integer> isoRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE);
                long exposure = exposureRange == null ? sweepExposureTimeNs : clamp(sweepExposureTimeNs, exposureRange.getLower(), exposureRange.getUpper());
                int iso = isoRange == null ? sweepIso : (int) clamp(sweepIso, isoRange.getLower(), isoRange.getUpper());
                builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_OFF);
                builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_OFF);
                builder.set(CaptureRequest.SENSOR_EXPOSURE_TIME, exposure);
                builder.set(CaptureRequest.SENSOR_SENSITIVITY, iso);
                builder.set(CaptureRequest.SENSOR_FRAME_DURATION, Math.max(exposure, 1_000_000_000L / Math.max(1, recordingFrameRate)));
            } else if (manualTracking) {
                Range<Long> exposureRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE);
                Range<Integer> isoRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE);
                long exposure = exposureRange == null ? trackingExposureTimeNs : clamp(trackingExposureTimeNs, exposureRange.getLower(), exposureRange.getUpper());
                long scaledIso = Math.round((double) lastIso * lastExposureTimeNs / Math.max(1L, exposure));
                int iso = isoRange == null ? (int) Math.max(1, Math.min(Integer.MAX_VALUE, scaledIso)) : (int) clamp(scaledIso, isoRange.getLower(), isoRange.getUpper());
                builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_OFF);
                builder.set(CaptureRequest.SENSOR_EXPOSURE_TIME, exposure);
                builder.set(CaptureRequest.SENSOR_SENSITIVITY, iso);
                int targetFrameRate = highSpeedRecordingActive ? highSpeedFrameRate : recordingFrameRate;
                builder.set(CaptureRequest.SENSOR_FRAME_DURATION, Math.max(exposure, 1_000_000_000L / Math.max(1, targetFrameRate)));
            } else if (sweepProfileActive && sweepAeCompensation != null) {
                Range<Integer> compensationRange = characteristics.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_RANGE);
                int compensation = compensationRange == null ? sweepAeCompensation
                        : (int) clamp(sweepAeCompensation, compensationRange.getLower(), compensationRange.getUpper());
                builder.set(CaptureRequest.CONTROL_AE_EXPOSURE_COMPENSATION, compensation);
            } else if (trackingProfileActive) {
                // Some logical/ultrawide cameras (including the A34 used for development)
                // do not expose MANUAL_SENSOR. Bias their normal AE as dark as the device
                // permits so it chooses a shorter exposure and leaves gain to compensate.
                Range<Integer> compensationRange = characteristics.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_RANGE);
                if (compensationRange != null && compensationRange.getLower() < 0) {
                    builder.set(CaptureRequest.CONTROL_AE_EXPOSURE_COMPENSATION, compensationRange.getLower());
                }
            }
            int[] videoStabilizationModes = characteristics.get(CameraCharacteristics.CONTROL_AVAILABLE_VIDEO_STABILIZATION_MODES);
            if (contains(videoStabilizationModes, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF)) builder.set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF);
            int[] opticalStabilizationModes = characteristics.get(CameraCharacteristics.LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION);
            if (contains(opticalStabilizationModes, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF)) builder.set(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF);
            int[] afModes = characteristics.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES);
            Float fixedFocus=sweepProfileActive&&sweepFocusDistance!=null?sweepFocusDistance:(lockCalibration||trackingProfileActive?lastFocusDistance:null);
            if (fixedFocus != null && contains(afModes, CaptureRequest.CONTROL_AF_MODE_OFF)) {
                builder.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_OFF);
                Float maximum=characteristics.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE);
                builder.set(CaptureRequest.LENS_FOCUS_DISTANCE,maximum==null?fixedFocus:Math.min(maximum,fixedFocus));
            } else if (contains(afModes, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO)) builder.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO);
            else if (contains(afModes, CaptureRequest.CONTROL_AF_MODE_AUTO)) builder.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_AUTO);
            else builder.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_OFF);
            Boolean aeLockAvailable = characteristics.get(CameraCharacteristics.CONTROL_AE_LOCK_AVAILABLE);
            Boolean awbLockAvailable = characteristics.get(CameraCharacteristics.CONTROL_AWB_LOCK_AVAILABLE);
            if (Boolean.TRUE.equals(aeLockAvailable)) builder.set(CaptureRequest.CONTROL_AE_LOCK, lockCalibration && !manualTracking && !manualSweep);
            if (Boolean.TRUE.equals(awbLockAvailable)) {
                boolean requestWhiteBalanceLock = lockCalibration || trackingProfileActive ||
                        (sweepProfileActive && sweepLockWhiteBalance);
                builder.set(CaptureRequest.CONTROL_AWB_LOCK, requestWhiteBalanceLock);
            }
            int[] antibandingModes = characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_ANTIBANDING_MODES);
            if (contains(antibandingModes, CaptureRequest.CONTROL_AE_ANTIBANDING_MODE_AUTO)) builder.set(CaptureRequest.CONTROL_AE_ANTIBANDING_MODE, CaptureRequest.CONTROL_AE_ANTIBANDING_MODE_AUTO);
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) {
                int[] rotateModes = characteristics.get(CameraCharacteristics.SCALER_AVAILABLE_ROTATE_AND_CROP_MODES);
                if (contains(rotateModes, CaptureRequest.SCALER_ROTATE_AND_CROP_NONE)) builder.set(CaptureRequest.SCALER_ROTATE_AND_CROP, CaptureRequest.SCALER_ROTATE_AND_CROP_NONE);
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
                int[] distortionModes = characteristics.get(CameraCharacteristics.DISTORTION_CORRECTION_AVAILABLE_MODES);
                if (contains(distortionModes, CaptureRequest.DISTORTION_CORRECTION_MODE_OFF)) builder.set(CaptureRequest.DISTORTION_CORRECTION_MODE, CaptureRequest.DISTORTION_CORRECTION_MODE_OFF);
                else if (contains(distortionModes, CaptureRequest.DISTORTION_CORRECTION_MODE_FAST)) builder.set(CaptureRequest.DISTORTION_CORRECTION_MODE, CaptureRequest.DISTORTION_CORRECTION_MODE_FAST);
                else if (contains(distortionModes, CaptureRequest.DISTORTION_CORRECTION_MODE_HIGH_QUALITY)) builder.set(CaptureRequest.DISTORTION_CORRECTION_MODE, CaptureRequest.DISTORTION_CORRECTION_MODE_HIGH_QUALITY);
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
                Range<Float> zoomRange = characteristics.get(CameraCharacteristics.CONTROL_ZOOM_RATIO_RANGE);
                if (zoomRange != null && zoomRange.contains(1f)) builder.set(CaptureRequest.CONTROL_ZOOM_RATIO, 1f);
            }
            int[] edgeModes = characteristics.get(CameraCharacteristics.EDGE_AVAILABLE_EDGE_MODES);
            if (contains(edgeModes, CaptureRequest.EDGE_MODE_OFF)) builder.set(CaptureRequest.EDGE_MODE, CaptureRequest.EDGE_MODE_OFF);
            int[] noiseModes = characteristics.get(CameraCharacteristics.NOISE_REDUCTION_AVAILABLE_NOISE_REDUCTION_MODES);
            if (contains(noiseModes, CaptureRequest.NOISE_REDUCTION_MODE_FAST)) builder.set(CaptureRequest.NOISE_REDUCTION_MODE, CaptureRequest.NOISE_REDUCTION_MODE_FAST);
            if (highSpeedRecordingActive && highSpeedFrameRate > 0) {
                builder.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, highSpeedFpsRange == null ? new Range<>(highSpeedFrameRate, highSpeedFrameRate) : highSpeedFpsRange);
            } else {
                Range<Integer>[] ranges = characteristics.get(CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES);
                Range<Integer> best = null;
                if (ranges != null) for (Range<Integer> range : ranges) {
                    if (range.getUpper() < 30 || range.getUpper() > recordingFrameRate) continue;
                    if (best == null || range.getUpper() > best.getUpper() || (range.getUpper().equals(best.getUpper()) && range.getLower() > best.getLower())) best = range;
                }
                if (best != null) builder.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, best);
            }
        } catch (Exception ignored) {}
    }

    private void configureHighSpeedRecording(CaptureRequest.Builder builder) {
        // Keep constrained-high-speed requests deliberately minimal. Some Samsung
        // HALs accept the advertised profile but fail the device after receiving
        // optional processing controls that are valid for ordinary sessions.
        builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_AUTO);
        builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON);
        builder.set(CaptureRequest.CONTROL_AWB_MODE, CaptureRequest.CONTROL_AWB_MODE_AUTO);
        int fps = Math.max(120, highSpeedFrameRate);
        builder.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, new Range<>(fps, fps));
        try {
            CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
            Boolean awbLockAvailable = characteristics.get(CameraCharacteristics.CONTROL_AWB_LOCK_AVAILABLE);
            if (Boolean.TRUE.equals(awbLockAvailable) && sweepLockWhiteBalance) {
                builder.set(CaptureRequest.CONTROL_AWB_LOCK, true);
            }
            if (sweepManual && sweepExposureTimeNs != null && sweepIso != null) {
                Range<Long> exposureRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_EXPOSURE_TIME_RANGE);
                Range<Integer> isoRange = characteristics.get(CameraCharacteristics.SENSOR_INFO_SENSITIVITY_RANGE);
                long exposure = exposureRange == null ? sweepExposureTimeNs : clamp(sweepExposureTimeNs, exposureRange.getLower(), exposureRange.getUpper());
                int iso = isoRange == null ? sweepIso : (int) clamp(sweepIso, isoRange.getLower(), isoRange.getUpper());
                builder.set(CaptureRequest.CONTROL_MODE, CaptureRequest.CONTROL_MODE_OFF);
                builder.set(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_OFF);
                builder.set(CaptureRequest.SENSOR_EXPOSURE_TIME, exposure);
                builder.set(CaptureRequest.SENSOR_SENSITIVITY, iso);
                builder.set(CaptureRequest.SENSOR_FRAME_DURATION, Math.max(exposure, 1_000_000_000L / fps));
            }
            int[] videoStabilizationModes = characteristics.get(CameraCharacteristics.CONTROL_AVAILABLE_VIDEO_STABILIZATION_MODES);
            if (contains(videoStabilizationModes, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF)) {
                builder.set(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_OFF);
            }
            int[] opticalStabilizationModes = characteristics.get(CameraCharacteristics.LENS_INFO_AVAILABLE_OPTICAL_STABILIZATION);
            if (contains(opticalStabilizationModes, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF)) {
                builder.set(CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE, CaptureRequest.LENS_OPTICAL_STABILIZATION_MODE_OFF);
            }
            int[] afModes = characteristics.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES);
            if(sweepFocusDistance!=null&&contains(afModes,CaptureRequest.CONTROL_AF_MODE_OFF)){
                Float maximum=characteristics.get(CameraCharacteristics.LENS_INFO_MINIMUM_FOCUS_DISTANCE);
                builder.set(CaptureRequest.CONTROL_AF_MODE,CaptureRequest.CONTROL_AF_MODE_OFF);
                builder.set(CaptureRequest.LENS_FOCUS_DISTANCE,maximum==null?sweepFocusDistance:Math.min(maximum,sweepFocusDistance));
            } else if (contains(afModes, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO)) {
                builder.set(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO);
            }
            // AE bias is the portable public Camera2 control available for
            // trading brightness for shutter speed in constrained high-speed.
            Range<Integer> compensationRange = characteristics.get(CameraCharacteristics.CONTROL_AE_COMPENSATION_RANGE);
            if (!sweepManual && compensationRange != null) {
                int requested = sweepAeCompensation == null ? compensationRange.getLower() : sweepAeCompensation;
                builder.set(CaptureRequest.CONTROL_AE_EXPOSURE_COMPENSATION,
                        (int) clamp(requested, compensationRange.getLower(), compensationRange.getUpper()));
            }
        } catch (Exception ignored) {}
    }

    private JSONObject captureSettings(TotalCaptureResult result) {
        JSONObject settings = new JSONObject();
        put(settings, "profile", activeProfileName());
        put(settings, "sessionType", calibrationStillSessionActive ? "jpeg-still-only" : highSpeedRecordingActive ? "constrained-high-speed" : recording ? "recording" : "preview");
        try {
            CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
            put(settings, "sensorOrientationDeg", characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION));
            Rect activeArray = characteristics.get(CameraCharacteristics.SENSOR_INFO_ACTIVE_ARRAY_SIZE);
            put(settings, "activeArray", activeArray == null ? null : new JSONArray(Arrays.asList(activeArray.left, activeArray.top, activeArray.right, activeArray.bottom)));
            Rect preCorrectionArray = characteristics.get(CameraCharacteristics.SENSOR_INFO_PRE_CORRECTION_ACTIVE_ARRAY_SIZE);
            put(settings, "preCorrectionActiveArray", preCorrectionArray == null ? null : new JSONArray(Arrays.asList(preCorrectionArray.left, preCorrectionArray.top, preCorrectionArray.right, preCorrectionArray.bottom)));
            Size pixelArray = characteristics.get(CameraCharacteristics.SENSOR_INFO_PIXEL_ARRAY_SIZE);
            put(settings, "pixelArraySize", pixelArray == null ? null : sizeJson(pixelArray));
            put(settings, "sensorTimestampSource", characteristics.get(CameraCharacteristics.SENSOR_INFO_TIMESTAMP_SOURCE));
        } catch (CameraAccessException error) {
            put(settings, "sensorOrientationDeg", null);
            put(settings, "activeArray", null);
            put(settings, "preCorrectionActiveArray", null);
            put(settings, "pixelArraySize", null);
            put(settings, "sensorTimestampSource", null);
        }
        put(settings, "cameraId", activeCameraId);
        put(settings, "physicalCameraId", Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q ? result.get(CaptureResult.LOGICAL_MULTI_CAMERA_ACTIVE_PHYSICAL_ID) : null);
        put(settings, "focalLengthMm", result.get(CaptureResult.LENS_FOCAL_LENGTH));
        put(settings, "focusDistanceDiopters", result.get(CaptureResult.LENS_FOCUS_DISTANCE));
        put(settings, "exposureTimeNs", result.get(CaptureResult.SENSOR_EXPOSURE_TIME));
        put(settings, "iso", result.get(CaptureResult.SENSOR_SENSITIVITY));
        put(settings, "frameDurationNs", result.get(CaptureResult.SENSOR_FRAME_DURATION));
        put(settings, "videoStabilizationMode", result.get(CaptureResult.CONTROL_VIDEO_STABILIZATION_MODE));
        put(settings, "opticalStabilizationMode", result.get(CaptureResult.LENS_OPTICAL_STABILIZATION_MODE));
        put(settings, "distortionCorrectionMode", Build.VERSION.SDK_INT >= Build.VERSION_CODES.P ? result.get(CaptureResult.DISTORTION_CORRECTION_MODE) : null);
        put(settings, "rotateAndCrop", Build.VERSION.SDK_INT >= Build.VERSION_CODES.S ? result.get(CaptureResult.SCALER_ROTATE_AND_CROP) : null);
        put(settings, "zoomRatio", Build.VERSION.SDK_INT >= Build.VERSION_CODES.R ? result.get(CaptureResult.CONTROL_ZOOM_RATIO) : null);
        put(settings, "afMode", result.get(CaptureResult.CONTROL_AF_MODE));
        put(settings, "controlMode", result.get(CaptureResult.CONTROL_MODE));
        put(settings, "aeMode", result.get(CaptureResult.CONTROL_AE_MODE));
        put(settings, "aeCompensation", result.get(CaptureResult.CONTROL_AE_EXPOSURE_COMPENSATION));
        put(settings, "awbMode", result.get(CaptureResult.CONTROL_AWB_MODE));
        put(settings, "aeLock", result.get(CaptureResult.CONTROL_AE_LOCK));
        put(settings, "awbLock", result.get(CaptureResult.CONTROL_AWB_LOCK));
        put(settings, "awbLockRequested", sweepProfileActive && sweepLockWhiteBalance);
        try {
            CameraCharacteristics characteristics = cameraManager.getCameraCharacteristics(activeCameraId);
            put(settings, "awbLockAvailable", characteristics.get(CameraCharacteristics.CONTROL_AWB_LOCK_AVAILABLE));
        } catch (CameraAccessException error) {
            put(settings, "awbLockAvailable", null);
        }
        RggbChannelVector gains = result.get(CaptureResult.COLOR_CORRECTION_GAINS);
        put(settings, "colorCorrectionGains", gains == null ? null : new JSONArray(Arrays.asList(gains.getRed(), gains.getGreenEven(), gains.getGreenOdd(), gains.getBlue())));
        ColorSpaceTransform transform = result.get(CaptureResult.COLOR_CORRECTION_TRANSFORM);
        if (transform != null) {
            android.util.Rational[] elements = new android.util.Rational[9];
            transform.copyElements(elements, 0);
            JSONArray matrix = new JSONArray();
            for (android.util.Rational element : elements) matrix.put(new JSONArray(Arrays.asList(element.getNumerator(), element.getDenominator())));
            put(settings, "colorCorrectionTransform", matrix);
        } else put(settings, "colorCorrectionTransform", null);
        put(settings, "edgeMode", result.get(CaptureResult.EDGE_MODE));
        put(settings, "noiseReductionMode", result.get(CaptureResult.NOISE_REDUCTION_MODE));
        Range<Integer> fps = result.get(CaptureResult.CONTROL_AE_TARGET_FPS_RANGE);
        put(settings, "fpsRange", fps == null ? null : new JSONArray(Arrays.asList(fps.getLower(), fps.getUpper())));
        Rect crop = result.get(CaptureResult.SCALER_CROP_REGION);
        put(settings, "cropRegion", crop == null ? null : new JSONArray(Arrays.asList(crop.left, crop.top, crop.right, crop.bottom)));
        float[] intrinsic=result.get(CaptureResult.LENS_INTRINSIC_CALIBRATION);
        if(intrinsic!=null){JSONArray values=new JSONArray();for(float value:intrinsic)values.put(Float.valueOf(value));put(settings,"intrinsicCalibration",values);}
        if(Build.VERSION.SDK_INT>=Build.VERSION_CODES.P){float[] distortion=result.get(CaptureResult.LENS_DISTORTION);if(distortion!=null){JSONArray values=new JSONArray();for(float value:distortion)values.put(Float.valueOf(value));put(settings,"distortion",values);}}
        put(settings, "previewSize", previewSize == null ? null : sizeJson(previewSize));
        Size appliedRecordingSize = highSpeedRecordingActive ? highSpeedRecordingSize : recordingSize;
        put(settings, "recordingSize", appliedRecordingSize == null ? null : sizeJson(appliedRecordingSize));
        put(settings, "highSpeedRecording", highSpeedRecordingActive);
        put(settings, "stillSize", stillSize == null ? null : sizeJson(stillSize));
        put(settings, "analysisSize", analysisSize == null ? null : sizeJson(analysisSize));
        put(settings, "trackingExposureTimeNsRequested", trackingProfileActive ? trackingExposureTimeNs : null);
        put(settings, "sweepConfiguration", sweepProfileActive ? sweepConfigurationJson() : null);
        String cropSignature = crop == null ? "none" : crop.left + "," + crop.top + "," + crop.right + "," + crop.bottom;
        String physicalId = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q ? result.get(CaptureResult.LOGICAL_MULTI_CAMERA_ACTIVE_PHYSICAL_ID) : null;
        String signature = activeCameraId + "|" + (physicalId == null ? "" : physicalId) + "|" + result.get(CaptureResult.LENS_FOCAL_LENGTH)
                + "|focus=" + result.get(CaptureResult.LENS_FOCUS_DISTANCE)
                + "|session=" + (calibrationStillSessionActive ? "jpeg-still-only" : highSpeedRecordingActive ? "constrained-high-speed" : recording ? "recording" : "preview")
                + "|" + cropSignature + "|" + result.get(CaptureResult.CONTROL_VIDEO_STABILIZATION_MODE)
                + "|" + result.get(CaptureResult.LENS_OPTICAL_STABILIZATION_MODE)
                + "|" + (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P ? result.get(CaptureResult.DISTORTION_CORRECTION_MODE) : "")
                + "|" + (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S ? result.get(CaptureResult.SCALER_ROTATE_AND_CROP) : "")
                + "|" + (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R ? result.get(CaptureResult.CONTROL_ZOOM_RATIO) : "")
                + "|" + sizeText(appliedRecordingSize) + "|" + sizeText(stillSize);
        put(settings, "configurationSignature", signature);
        return settings;
    }

    private void failCameraStart(String requestId, String message) {
        cameraRequested = false;
        startRequestId = "";
        closeCamera(true);
        emit(error(requestId, message));
    }

    private boolean surfaceReady() {
        Surface surface = previewView.getHolder().getSurface();
        return surface != null && surface.isValid();
    }

    private void updatePreviewLayout() {
        preview.fitSurface(previewSize);
    }

    private void closeSession() { if (session != null) { try { session.close(); } catch (Exception ignored) {} session = null; } previewSurface = null; }
    private boolean disableAnalysisReader() {
        if (analysisReader == null) return false;
        try { analysisReader.close(); } catch (Exception ignored) {}
        analysisReader = null;
        analysisSize = null;
        return true;
    }
    private boolean disableFullResolutionStill() {
        if (stillReader == null) return false;
        try { stillReader.close(); } catch (Exception ignored) {}
        stillReader = null;
        stillSize = null;
        return true;
    }
    private void closeCamera(boolean hide) {
        drainingRecordingRequestId = "";
        recordingSequenceId = -1;
        if (!pendingStillRequestId.isEmpty() && stillCapturePairer.pendingCount() > 0) failPendingStill(pendingStillRequestId, "Camera closed before the still image and capture result were paired.");
        stillCapturePairer.clear();
        pendingPreviewRequestId = "";
        pendingProfileRequestId = "";
        pendingMonitorExposureRequestId = "";
        pendingStillRequestId = "";
        pendingStillCaptureId = "";
        pendingStillOptions = null;
        pendingStillStrict = false;
        pendingStillWriting = false;
        calibrationProfileActive = false;
        trackingProfileActive = false;
        lastFocusDistance = null;
        lastExposureTimeNs = null;
        lastIso = null;
        lastAppliedSettings = null;
        closeSession();
        if (camera != null) {
            camera.close();
            camera = null;
        }
        releaseRecorder();
        stopPcmAudio();
        if (stillReader != null) { try { stillReader.close(); } catch (Exception ignored) {} stillReader = null; }
        disableAnalysisReader();
        recording = false;
        if (hide) activity.runOnUiThread(preview::hideAndClear);
    }
    private void releaseRecorder() { if (recorder != null) { try { recorder.reset(); recorder.release(); } catch (Exception ignored) {} recorder = null; } }
    void destroy() {
        Handler handler = cameraHandler;
        HandlerThread thread = cameraThread;
        cameraHandler = null;
        cameraThread = null;
        if (handler != null) handler.post(() -> {
            if (cameraRequested || recording || pcmRecorder != null) onHostPauseNow();
            else closeCamera(true);
            if (thread != null) thread.quitSafely();
            stillIoExecutor.shutdown();
        });
    }
    private void startThread() { cameraThread = new HandlerThread("RobotStudioCamera2"); cameraThread.start(); cameraHandler = new Handler(cameraThread.getLooper()); }
    private void postCamera(Runnable action) {
        Handler handler = cameraHandler;
        if (handler != null) handler.post(action);
    }
    private void runOnUiThreadAndWait(Runnable action) throws Exception {
        if (Looper.myLooper() == Looper.getMainLooper()) {
            action.run();
            return;
        }
        CountDownLatch done = new CountDownLatch(1);
        activity.runOnUiThread(() -> {
            try { action.run(); }
            finally { done.countDown(); }
        });
        if (!done.await(2, TimeUnit.SECONDS)) throw new IllegalStateException("Camera preview layout timed out.");
    }
    private boolean hasCameraPermission() { return activity.checkSelfPermission(Manifest.permission.CAMERA) == android.content.pm.PackageManager.PERMISSION_GRANTED; }
    private boolean hasMicrophonePermission() { return activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == android.content.pm.PackageManager.PERMISSION_GRANTED; }
    private boolean hasPermissions(boolean audio) { if (activity.checkSelfPermission(Manifest.permission.CAMERA) != android.content.pm.PackageManager.PERMISSION_GRANTED) return false; return !audio || activity.checkSelfPermission(Manifest.permission.RECORD_AUDIO) == android.content.pm.PackageManager.PERMISSION_GRANTED; }
    private String[] requiredPermissions(boolean audio) { return audio ? new String[]{Manifest.permission.CAMERA, Manifest.permission.RECORD_AUDIO} : new String[]{Manifest.permission.CAMERA}; }
    private static boolean contains(int[] values, int expected) { if (values != null) for (int value : values) if (value == expected) return true; return false; }
    private static long clamp(long value, long minimum, long maximum) { return Math.max(minimum, Math.min(maximum, value)); }
    private boolean isActiveRecordingFile(File file) {
        return recording && file != null && (file.equals(recordingFile) || file.equals(pcmAudioFile) || file.equals(pcmMetadataFile));
    }
    private static Size chooseSize(Size[] sizes, int preferredWidth, int preferredHeight) { if (sizes == null || sizes.length == 0) return new Size(1280, 720); return Arrays.stream(sizes).filter(size -> size.getWidth() <= preferredWidth && size.getHeight() <= preferredHeight).min(Comparator.comparingLong(size -> Math.abs((long) size.getWidth() * preferredHeight - (long) size.getHeight() * preferredWidth) + Math.abs((long) size.getWidth() * size.getHeight() - (long) preferredWidth * preferredHeight))).orElse(sizes[0]); }
    private static Size chooseLargestSafeJpegSize(Size[] sizes, long availableStorageBytes, long maxHeapBytes) {
        if (sizes == null || sizes.length == 0) return null;
        long memoryBudget = Math.max(32L * 1024 * 1024, maxHeapBytes / 3);
        long diskBudget = Math.max(0L, availableStorageBytes - 128L * 1024 * 1024);
        Size best = null;
        for (Size size : sizes) {
            long pixels = (long) size.getWidth() * size.getHeight();
            // Budget two compressed JPEG buffers at a conservative 0.4 bytes/pixel,
            // plus nine originals at 0.5 bytes/pixel; retain 128 MiB free storage.
            if (pixels * 0.8 > memoryBudget || pixels * 4.5 > diskBudget) continue;
            if (size.getWidth() == 3840 && size.getHeight() == 2160) return size;
            if (best == null || pixels > (long) best.getWidth() * best.getHeight()) best = size;
        }
        return best;
    }
    private int jpegOrientation(int sensorOrientation, Integer facing) {
        int rotation = activity.getWindowManager().getDefaultDisplay().getRotation();
        int deviceDegrees = rotation == Surface.ROTATION_90 ? 90 : rotation == Surface.ROTATION_180 ? 180 : rotation == Surface.ROTATION_270 ? 270 : 0;
        return facing != null && facing == CameraCharacteristics.LENS_FACING_FRONT
                ? (sensorOrientation + deviceDegrees) % 360
                : (sensorOrientation - deviceDegrees + 360) % 360;
    }
    private static JSONObject sizeJson(Size size) { JSONObject value = new JSONObject(); put(value, "width", size.getWidth()); put(value, "height", size.getHeight()); return value; }
    private static String sizeText(Size size) { return size == null ? "none" : size.getWidth() + "x" + size.getHeight(); }
    private String activeProfileName() { return sweepProfileActive ? "camera-settings-sweep" : calibrationProfileActive ? "calibration-locked" : trackingProfileActive ? "tracking-locked" : "shot-analysis"; }
    private static String safeName(String value) { return (value == null ? "capture" : value).replaceAll("[^A-Za-z0-9._-]", "_"); }
    void emit(JSONObject detail) { String script = "window.__nativeCameraEvent&&window.__nativeCameraEvent(" + JSONObject.quote(detail.toString()) + ")"; activity.runOnUiThread(() -> webView.evaluateJavascript(script, null)); }
    private static JSONObject event(String type, String requestId) { JSONObject object = new JSONObject(); put(object, "type", type); put(object, "requestId", requestId); return object; }
    private static JSONObject error(String requestId, String message) { JSONObject object = event("error", requestId); put(object, "message", message == null ? "Native camera error" : message); return object; }
    private static void put(JSONObject object, String key, Object value) { try { object.put(key, value == null ? JSONObject.NULL : value); } catch (Exception ignored) {} }
    private static void add(JSONArray array, Object value) { try { array.put(value == null ? JSONObject.NULL : value); } catch (Exception ignored) { array.put(JSONObject.NULL); } }
}
