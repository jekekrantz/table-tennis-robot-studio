package studio.tabletennis.robot;

import android.annotation.SuppressLint;
import android.media.AudioFormat;
import android.media.AudioDeviceInfo;
import android.media.AudioRecord;
import android.media.AudioRecordingConfiguration;
import android.media.AudioTimestamp;
import android.media.MediaRecorder;
import android.media.audiofx.AudioEffect;
import android.os.Build;
import android.os.SystemClock;

import org.json.JSONObject;
import org.json.JSONArray;

import java.io.File;
import java.io.FileOutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Records uncompressed mono PCM plus monotonic clock anchors for impact timing. */
final class NativePcmRecorder {
    private static final int SAMPLE_RATE = 48_000;
    private static final int CHANNELS = 1;
    private static final int BYTES_PER_SAMPLE = 2;
    private static final int LEVEL_WINDOW_FRAMES = 480; // 10 ms at 48 kHz.
    private static final int MAX_LEVEL_WINDOWS = 60_000;

    private AudioRecord recorder;
    private Thread thread;
    private volatile boolean running;
    private volatile String threadError = "";
    private File wavFile;
    private File metadataFile;
    private volatile long pcmBytes;
    private long startElapsedRealtimeNs;
    private long startEpochMs;
    private long stopElapsedRealtimeNs;
    private int audioSource;
    private int bufferBytes;
    private Long firstFramePosition;
    private Long firstFrameTimeNs;
    private Long lastFramePosition;
    private Long lastFrameTimeNs;
    private String audioTimestampTimebase = "unknown";
    private final List<LevelWindow> levelWindows = new ArrayList<>();
    private final JSONArray configurationChanges = new JSONArray();
    private final JSONArray timestampAnchors = new JSONArray();
    private String previousConfiguration = "";
    private long lastConfigurationCheckNs;
    private long lastSavedAnchorNs;
    private long levelWindowStartFrame;
    private int levelWindowSamples;
    private double levelSquareSum;
    private int levelPeak;

    @SuppressLint("MissingPermission") // NativeCameraManager verifies RECORD_AUDIO before constructing this recorder.
    void start(File wav, File metadata) throws Exception {
        if (running || recorder != null) throw new IllegalStateException("PCM recording is already active.");
        wavFile = wav;
        metadataFile = metadata;
        pcmBytes = 0;
        threadError = "";
        firstFramePosition = null;
        firstFrameTimeNs = null;
        lastFramePosition = null;
        lastFrameTimeNs = null;
        audioTimestampTimebase = "unknown";
        levelWindows.clear();
        levelWindowStartFrame = 0;
        levelWindowSamples = 0;
        levelSquareSum = 0;
        levelPeak = 0;
        bufferBytes = Math.max(
                AudioRecord.getMinBufferSize(SAMPLE_RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT) * 2,
                SAMPLE_RATE * BYTES_PER_SAMPLE / 5
        );
        Exception lastError = null;
        int[] sources = {
                MediaRecorder.AudioSource.UNPROCESSED,
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                MediaRecorder.AudioSource.MIC
        };
        for (int source : sources) {
            try {
                AudioRecord candidate = new AudioRecord.Builder()
                        .setAudioSource(source)
                        .setAudioFormat(new AudioFormat.Builder()
                                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                                .setSampleRate(SAMPLE_RATE)
                                .setChannelMask(AudioFormat.CHANNEL_IN_MONO)
                                .build())
                        .setBufferSizeInBytes(bufferBytes)
                        .build();
                if (candidate.getState() != AudioRecord.STATE_INITIALIZED) {
                    candidate.release();
                    continue;
                }
                recorder = candidate;
                audioSource = source;
                break;
            } catch (Exception error) {
                lastError = error;
            }
        }
        if (recorder == null) {
            throw new IllegalStateException(
                    "No usable unprocessed or microphone PCM input is available.", lastError
            );
        }

        try {
            try (FileOutputStream output = new FileOutputStream(wavFile)) {
                output.write(new byte[44]);
            }
            recorder.startRecording();
            if (recorder.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) {
                throw new IllegalStateException("Android did not start PCM audio recording.");
            }
        } catch (Exception error) {
            try { recorder.release(); } catch (Exception ignored) {}
            recorder = null;
            if (wavFile != null) wavFile.delete();
            throw error;
        }
        startElapsedRealtimeNs = SystemClock.elapsedRealtimeNanos();
        startEpochMs = System.currentTimeMillis();
        captureTimestamp(true);
        captureConfiguration();
        running = true;
        thread = new Thread(this::recordLoop, "RobotStudioPcmAudio");
        thread.start();
    }

    void requestStop() {
        if (!running) return;
        running = false;
        AudioRecord active = recorder;
        if (active != null) {
            captureTimestamp(false);
            try { active.stop(); } catch (Exception ignored) {}
        }
        stopElapsedRealtimeNs = SystemClock.elapsedRealtimeNanos();
    }

    JSONObject stop() {
        requestStop();
        AudioRecord active = recorder;
        Thread activeThread = thread;
        if (activeThread != null) {
            try { activeThread.join(2500); } catch (InterruptedException error) { Thread.currentThread().interrupt(); }
        }
        captureTimestamp(false);
        if (active != null) {
            try { active.release(); } catch (Exception ignored) {}
        }
        recorder = null;
        thread = null;
        try { patchWaveHeader(); }
        catch (Exception error) { if (threadError.isEmpty()) threadError = error.getMessage(); }

        JSONObject result = metadataJson();
        try (FileOutputStream output = new FileOutputStream(metadataFile)) {
            output.write(result.toString(2).getBytes(StandardCharsets.UTF_8));
        } catch (Exception error) {
            put(result, "metadataWriteError", error.getMessage());
        }
        return result;
    }

    boolean isRunning() {
        return running;
    }

    JSONObject health() {
        JSONObject result = new JSONObject();
        put(result, "running", running);
        put(result, "sampleFrames", pcmBytes / BYTES_PER_SAMPLE);
        put(result, "error", threadError.isEmpty() ? null : threadError);
        return result;
    }

    JSONObject liveStateJson() {
        List<LevelWindow> snapshot;
        synchronized (levelWindows) {
            int from = Math.max(0, levelWindows.size() - 3_000); // Retain 30 seconds for live decisions.
            snapshot = new ArrayList<>(levelWindows.subList(from, levelWindows.size()));
        }
        JSONObject result = new JSONObject();
        put(result, "running", running);
        put(result, "sampleRateHz", SAMPLE_RATE);
        put(result, "startElapsedRealtimeNs", startElapsedRealtimeNs);
        put(result, "startEpochMs", startEpochMs);
        put(result, "audioTimestampTimebase", audioTimestampTimebase);
        put(result, "firstAudioFramePosition", firstFramePosition);
        put(result, "firstAudioFrameMonotonicNs", firstFrameTimeNs);
        put(result, "acousticImpactCandidates", impactCandidates(snapshot));
        put(result, "levelWindowCount", snapshot.size());
        put(result, "error", threadError.isEmpty() ? null : threadError);
        return result;
    }

    private void recordLoop() {
        byte[] buffer = new byte[Math.max(4096, bufferBytes / 2)];
        try (FileOutputStream output = new FileOutputStream(wavFile, true)) {
            while (running) {
                int read = recorder.read(buffer, 0, buffer.length, AudioRecord.READ_BLOCKING);
                if (read > 0) {
                    output.write(buffer, 0, read);
                    accumulateLevels(buffer, read);
                    pcmBytes += read;
                    captureTimestamp(false);
                    if (running && SystemClock.elapsedRealtimeNanos() - lastConfigurationCheckNs >= 250_000_000L) captureConfiguration();
                } else if (read < 0 && running) {
                    threadError = "AudioRecord read failed with code " + read;
                    break;
                }
            }
        } catch (Exception error) {
            threadError = error.getMessage() == null ? error.getClass().getSimpleName() : error.getMessage();
        }
    }

    private void captureTimestamp(boolean first) {
        AudioRecord active = recorder;
        if (active == null) return;
        AudioTimestamp timestamp = new AudioTimestamp();
        try {
            int timebase = Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q
                    ? AudioTimestamp.TIMEBASE_BOOTTIME
                    : AudioTimestamp.TIMEBASE_MONOTONIC;
            if (active.getTimestamp(timestamp, timebase) != AudioRecord.SUCCESS) return;
            audioTimestampTimebase = timebase == AudioTimestamp.TIMEBASE_BOOTTIME ? "boottime" : "monotonic";
            if (first || firstFramePosition == null) {
                firstFramePosition = timestamp.framePosition;
                firstFrameTimeNs = timestamp.nanoTime;
            }
            lastFramePosition = timestamp.framePosition;
            lastFrameTimeNs = timestamp.nanoTime;
            synchronized (timestampAnchors) {
                if (timestampAnchors.length() == 0 || timestamp.nanoTime - lastSavedAnchorNs >= 1_000_000_000L) {
                    timestampAnchors.put(new JSONArray().put(timestamp.framePosition).put(timestamp.nanoTime));
                    lastSavedAnchorNs = timestamp.nanoTime;
                }
            }
        } catch (Exception ignored) {}
    }

    private void captureConfiguration() {
        lastConfigurationCheckNs = SystemClock.elapsedRealtimeNanos();
        JSONObject configuration = new JSONObject();
        try {
            AudioDeviceInfo device = recorder.getRoutedDevice();
            if (device != null) {
                put(configuration, "deviceId", device.getId());
                put(configuration, "deviceType", device.getType());
                put(configuration, "deviceName", String.valueOf(device.getProductName()));
            }
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                AudioRecordingConfiguration active = recorder.getActiveRecordingConfiguration();
                if (active != null) {
                    put(configuration, "silenced", active.isClientSilenced());
                    put(configuration, "source", sourceName(active.getAudioSource()));
                    put(configuration, "deviceSampleRateHz", active.getFormat().getSampleRate());
                    put(configuration, "deviceChannels", active.getFormat().getChannelCount());
                    put(configuration, "deviceEncoding", active.getFormat().getEncoding());
                    put(configuration, "effects", audioEffectNames(active.getEffects()));
                    put(configuration, "clientEffects", audioEffectNames(active.getClientEffects()));
                }
            }
        } catch (RuntimeException error) {
            put(configuration, "inspectionError", error.getClass().getSimpleName());
        }
        String signature = configuration.toString();
        if (signature.equals(previousConfiguration)) return;
        previousConfiguration = signature;
        put(configuration, "elapsedRealtimeNs", lastConfigurationCheckNs);
        put(configuration, "sampleFramesWritten", pcmBytes / BYTES_PER_SAMPLE);
        configurationChanges.put(configuration);
    }

    private static JSONArray audioEffectNames(List<AudioEffect.Descriptor> effects) {
        JSONArray names = new JSONArray();
        for (AudioEffect.Descriptor effect : effects) names.put(effect.name);
        return names;
    }

    private void accumulateLevels(byte[] bytes, int length) {
        int complete = length - length % BYTES_PER_SAMPLE;
        for (int offset = 0; offset < complete; offset += BYTES_PER_SAMPLE) {
            int sample = (short) ((bytes[offset] & 0xff) | (bytes[offset + 1] << 8));
            levelSquareSum += (double) sample * sample;
            levelPeak = Math.max(levelPeak, Math.abs(sample));
            levelWindowSamples += 1;
            if (levelWindowSamples >= LEVEL_WINDOW_FRAMES) finishLevelWindow();
        }
    }

    private void finishLevelWindow() {
        if (levelWindowSamples <= 0) return;
        if (levelWindows.size() < MAX_LEVEL_WINDOWS) {
            double rms = Math.sqrt(levelSquareSum / levelWindowSamples) / 32768.0;
            double peak = levelPeak / 32768.0;
            synchronized (levelWindows) {
                levelWindows.add(new LevelWindow(levelWindowStartFrame, rms, peak));
            }
        }
        levelWindowStartFrame += levelWindowSamples;
        levelWindowSamples = 0;
        levelSquareSum = 0;
        levelPeak = 0;
    }

    private void patchWaveHeader() throws Exception {
        if (wavFile == null || !wavFile.isFile()) return;
        long dataBytes = Math.max(0, wavFile.length() - 44);
        pcmBytes = dataBytes;
        try (RandomAccessFile output = new RandomAccessFile(wavFile, "rw")) {
            output.seek(0);
            output.writeBytes("RIFF");
            writeLittleEndian(output, 36 + dataBytes, 4);
            output.writeBytes("WAVEfmt ");
            writeLittleEndian(output, 16, 4);
            writeLittleEndian(output, 1, 2);
            writeLittleEndian(output, CHANNELS, 2);
            writeLittleEndian(output, SAMPLE_RATE, 4);
            writeLittleEndian(output, (long) SAMPLE_RATE * CHANNELS * BYTES_PER_SAMPLE, 4);
            writeLittleEndian(output, CHANNELS * BYTES_PER_SAMPLE, 2);
            writeLittleEndian(output, BYTES_PER_SAMPLE * 8, 2);
            output.writeBytes("data");
            writeLittleEndian(output, dataBytes, 4);
        }
    }

    private JSONObject metadataJson() {
        finishLevelWindow();
        JSONObject result = new JSONObject();
        put(result, "schema", "table-tennis-robot-studio/pcm-audio/v1");
        put(result, "sampleRateHz", SAMPLE_RATE);
        put(result, "channels", CHANNELS);
        put(result, "encoding", "pcm-s16le");
        put(result, "audioSource", sourceName(audioSource));
        put(result, "bufferBytes", bufferBytes);
        put(result, "pcmBytes", pcmBytes);
        put(result, "sampleFrames", pcmBytes / (CHANNELS * BYTES_PER_SAMPLE));
        put(result, "startElapsedRealtimeNs", startElapsedRealtimeNs);
        put(result, "startEpochMs", startEpochMs);
        put(result, "stopElapsedRealtimeNs", stopElapsedRealtimeNs);
        put(result, "firstAudioFramePosition", firstFramePosition);
        put(result, "firstAudioFrameMonotonicNs", firstFrameTimeNs);
        put(result, "lastAudioFramePosition", lastFramePosition);
        put(result, "lastAudioFrameMonotonicNs", lastFrameTimeNs);
        put(result, "audioTimestampTimebase", audioTimestampTimebase);
        put(result, "timestampAnchorLayout", new JSONArray(Arrays.asList("framePosition", "timeNs")));
        put(result, "timestampAnchors", timestampAnchors);
        put(result, "configurationChanges", configurationChanges);
        put(result, "firstAudioFrameElapsedRealtimeNs", "boottime".equals(audioTimestampTimebase) ? firstFrameTimeNs : null);
        put(result, "lastAudioFrameElapsedRealtimeNs", "boottime".equals(audioTimestampTimebase) ? lastFrameTimeNs : null);
        put(result, "wavSourceName", wavFile == null ? null : wavFile.getName());
        put(result, "metadataSourceName", metadataFile == null ? null : metadataFile.getName());
        put(result, "audioLevelWindowFrames", LEVEL_WINDOW_FRAMES);
        put(result, "audioLevelCount", levelWindows.size());
        put(result, "audioLevelLayout", new org.json.JSONArray(Arrays.asList("startFrame", "rms", "peak")));
        org.json.JSONArray levels = new org.json.JSONArray();
        for (LevelWindow window : levelWindows) {
            org.json.JSONArray row = new org.json.JSONArray();
            row.put(window.startFrame);
            put(row, window.rms);
            put(row, window.peak);
            levels.put(row);
        }
        put(result, "audioLevels", levels);
        put(result, "acousticImpactCandidates", impactCandidates());
        put(result, "audioLevelsTruncated", levelWindows.size() >= MAX_LEVEL_WINDOWS);
        put(result, "error", threadError.isEmpty() ? null : threadError);
        return result;
    }

    private org.json.JSONArray impactCandidates() {
        List<LevelWindow> snapshot;
        synchronized (levelWindows) { snapshot = new ArrayList<>(levelWindows); }
        return impactCandidates(snapshot);
    }

    private org.json.JSONArray impactCandidates(List<LevelWindow> windows) {
        org.json.JSONArray candidates = new org.json.JSONArray();
        if (windows.size() < 5) return candidates;
        double[] rmsValues = new double[windows.size()];
        for (int index = 0; index < windows.size(); index += 1) rmsValues[index] = windows.get(index).rms;
        double median = median(rmsValues);
        double[] deviations = new double[rmsValues.length];
        for (int index = 0; index < rmsValues.length; index += 1) deviations[index] = Math.abs(rmsValues[index] - median);
        double mad = median(deviations);
        double[] peakValues = new double[windows.size()];
        for (int index = 0; index < windows.size(); index += 1) peakValues[index] = windows.get(index).peak;
        double peakMedian = median(peakValues);
        double[] peakDeviations = new double[peakValues.length];
        for (int index = 0; index < peakValues.length; index += 1) peakDeviations[index] = Math.abs(peakValues[index] - peakMedian);
        double peakMad = median(peakDeviations);
        // Raw UNPROCESSED microphones can be much quieter than normalized media audio.
        // Estimate both gates from the recording itself while retaining small absolute
        // floors that reject the A34's measured idle noise.
        double threshold = Math.max(.0005, median + Math.max(.00025, 8 * mad));
        double peakThreshold = Math.max(.002, peakMedian + Math.max(.001, 8 * peakMad));
        int lastAccepted = -10;
        for (int index = 2; index + 2 < windows.size(); index += 1) {
            LevelWindow current = windows.get(index);
            if (current.rms < threshold || current.peak < peakThreshold || index - lastAccepted < 4) continue;
            boolean localMaximum = true;
            for (int neighbor = index - 2; neighbor <= index + 2; neighbor += 1) {
                if (neighbor != index && windows.get(neighbor).rms > current.rms) localMaximum = false;
            }
            if (!localMaximum) continue;
            long centerFrame = current.startFrame + LEVEL_WINDOW_FRAMES / 2;
            JSONObject candidate = new JSONObject();
            put(candidate, "sampleFrame", centerFrame);
            put(candidate, "timeMonotonicNs", firstFrameTimeNs == null || firstFramePosition == null ? null
                    : firstFrameTimeNs + Math.round((centerFrame - firstFramePosition) * 1_000_000_000.0 / SAMPLE_RATE));
            put(candidate, "rms", current.rms);
            put(candidate, "peak", current.peak);
            put(candidate, "threshold", threshold);
            put(candidate, "peakThreshold", peakThreshold);
            put(candidate, "timestampTimebase", audioTimestampTimebase);
            put(candidate, "timeElapsedRealtimeNs", "boottime".equals(audioTimestampTimebase)
                    ? firstFrameTimeNs + Math.round((centerFrame - firstFramePosition) * 1_000_000_000.0 / SAMPLE_RATE)
                    : null);
            candidates.put(candidate);
            lastAccepted = index;
        }
        return candidates;
    }

    private static double median(double[] values) {
        if (values.length == 0) return 0;
        double[] sorted = values.clone();
        Arrays.sort(sorted);
        int middle = sorted.length / 2;
        return sorted.length % 2 == 0 ? (sorted[middle - 1] + sorted[middle]) / 2 : sorted[middle];
    }

    private static final class LevelWindow {
        final long startFrame;
        final double rms;
        final double peak;

        LevelWindow(long startFrame, double rms, double peak) {
            this.startFrame = startFrame;
            this.rms = rms;
            this.peak = peak;
        }
    }

    private static String sourceName(int source) {
        if (source == MediaRecorder.AudioSource.UNPROCESSED) return "unprocessed";
        if (source == MediaRecorder.AudioSource.VOICE_RECOGNITION) return "voice-recognition";
        if (source == MediaRecorder.AudioSource.MIC) return "mic";
        return String.valueOf(source);
    }

    private static void writeLittleEndian(RandomAccessFile output, long value, int bytes) throws Exception {
        for (int index = 0; index < bytes; index += 1) output.write((int) ((value >> (8 * index)) & 0xff));
    }

    private static void put(JSONObject object, String key, Object value) {
        try { object.put(key, value == null ? JSONObject.NULL : value); } catch (Exception ignored) {}
    }

    private static void put(org.json.JSONArray array, Object value) {
        try { array.put(value == null ? JSONObject.NULL : value); } catch (Exception ignored) { array.put(JSONObject.NULL); }
    }
}
