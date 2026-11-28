"""Map the packaged audio detector's proposals onto the trajectory clock."""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import json
import math

import numpy as np
from scipy.ndimage import gaussian_filter1d

from tools.inspect_tracking_timing import audio_clock

SOUND_SPEED = 343.
NOMINAL_ONSET_SIGMA_S = .004
MODEL_DIR = Path(__file__).resolve().parents[1] / "vendor/table_tennis_audio/models"
TRAINED_MODEL_DIR = (Path(__file__).resolve().parents[1] /
                     "artifacts/audio-detector-training/2026-11-24-25-vision-v1/trained-weights")


@lru_cache(maxsize=1)
def engine():
    from vendor.table_tennis_audio.ttaudio import AudioImpactSystem
    prescorer = TRAINED_MODEL_DIR / "prescorer.joblib"
    cnn = TRAINED_MODEL_DIR / "cnn.pt"
    if prescorer.is_file() and cnn.is_file():
        return AudioImpactSystem(prescorer_path=prescorer, cnn_path=cnn)
    return AudioImpactSystem()


@dataclass
class ImpactProposals:
    wave: np.ndarray
    result: dict
    zero_s: float
    wav_seconds_scale: float
    clock_sigma_s: float
    _dense_response: dict | None = None
    _smoothed_response: tuple | None = None

    @property
    def sigma_s(self):
        # The camera center proxies the microphone, with a 15 cm allowance.
        return math.hypot(NOMINAL_ONSET_SIGMA_S, self.clock_sigma_s, .15 / SOUND_SPEED)

    def corrected_time(self, candidate, xyz, camera_center):
        distance = np.linalg.norm(np.asarray(xyz) - camera_center, axis=-1)
        return self.zero_s + candidate["microphone_time_ms"] * .001 * self.wav_seconds_scale - distance / SOUND_SPEED

    def score_range(self, step_ms=4.):
        """Dense, WAV-relative CNN response for soft impact-time guidance."""
        if self._dense_response is not None and step_ms == 4.:
            return self._dense_response
        response = engine().score_audio_range(self.wave, step_ms=step_ms)
        dense = {"timesMs": response["times_ms"].astype(float).tolist(),
                 "durationMs": float(len(self.wave) / 48.),
                 "impactScores": response["impact_scores"].astype(float).tolist(),
                 "scoreCalibrated": False}
        if step_ms == 4.:
            self._dense_response = dense
        return dense

    def support_at_arrival(self, arrival_camera_s):
        """Bounded, clock-blurred detector response at microphone arrival time."""
        if self._smoothed_response is None:
            dense = self.score_range()
            times = np.asarray(dense["timesMs"], dtype=float)
            scores = np.clip(np.asarray(dense["impactScores"], dtype=float), 0., 1.)
            spacing = float(np.median(np.diff(times)))
            scores = gaussian_filter1d(scores, self.sigma_s * 1000. / spacing, mode="nearest")
            self._smoothed_response=(times,scores)
        times,scores=self._smoothed_response
        local_ms = (np.asarray(arrival_camera_s, dtype=float) - self.zero_s) * 1000. / self.wav_seconds_scale
        raw = np.interp(local_ms, times, scores, left=0., right=0.)
        return .05 + .95 * np.clip(raw, 0., 1.)

    def support_at_impact(self, impact_camera_s, xyz, camera_center):
        distance = np.linalg.norm(np.asarray(xyz, dtype=float) - np.asarray(camera_center, dtype=float), axis=-1)
        return self.support_at_arrival(np.asarray(impact_camera_s) + distance / SOUND_SPEED)

    def expand(self):
        old_count = len(self.result["audio_candidates"])
        self.result = engine().expand(self.result, self.wave, target=12)
        return self.result["audio_candidates"][old_count:]


class RecordingAudio:
    def __init__(self, wav_path, metadata, sensor_zero_ns, *, clock_sigma_s):
        from vendor.table_tennis_audio.ttaudio.inference import read_audio, SR
        self.rate = SR
        clock = audio_clock(metadata)
        if clock["timebase"] != "boottime":
            raise ValueError("Expected audio hardware timestamps in the camera boot timebase")
        from soundfile import info
        wav_info = info(wav_path)
        if wav_info.frames != metadata["sampleFrames"] or wav_info.samplerate != clock["nominalRateHz"]:
            raise ValueError("WAV header and hardware timestamp metadata disagree")
        self.wave = read_audio(wav_path)
        self.zero_s = (clock["sampleZeroHardwareTimeNs"] - int(sensor_zero_ns)) * 1e-9
        self.scale = clock["nominalRateHz"] / clock["hardwareRateHz"]
        anchors = np.asarray(metadata.get("timestampAnchors", []))
        if anchors.size:
            errors_s = (anchors[:, 1] - clock["sampleZeroHardwareTimeNs"]) * 1e-9
            errors_s -= anchors[:, 0] / clock["hardwareRateHz"]
            clock_sigma_s = max(clock_sigma_s, float(np.quantile(abs(errors_s), .95)))
        self.clock_sigma_s = clock_sigma_s

    @classmethod
    def from_native(cls, recording):
        return cls(recording.file(".wav"), json.loads(recording.file("-audio.json").read_text()),
                   recording.sensor_ns[0], clock_sigma_s=.005)

    @classmethod
    def from_legacy(cls, folder):
        manifest = json.loads((folder / "manifest.json").read_text())
        prefix = manifest["requestedCapture"]["captureId"]
        side = json.loads((folder / f"{prefix}.json").read_text())
        requested = str(side["requested"]["cameraId"])
        camera = next(c for c in side["cameraMetadata"]["cameras"] if str(c["cameraId"]) == requested)
        if camera["timestampSource"] != "realtime":
            raise ValueError("Legacy camera timestamps are not in the audio boot timebase")
        batch = side["frameMetadata"]
        zero_ns = batch["frames"][0][batch["layout"].index("sensorTimestampNs")]
        # Recorded PTS was rebased by MediaRecorder. This follows the existing
        # legacy clock convention and allows for uncertain first-frame alignment.
        return cls(folder / f"{prefix}.wav", json.loads((folder / f"{prefix}-audio.json").read_text()),
                   zero_ns, clock_sigma_s=.020)

    def infer(self, window=None):
        start, stop = 0, len(self.wave)
        if window is not None:
            start, stop = np.clip(
                np.rint((np.asarray(window) - self.zero_s) * self.rate / self.scale).astype(int), 0, stop)
        wave = self.wave[start:stop]
        if len(wave) < self.rate // 4:
            return None
        return ImpactProposals(wave, engine().infer(wave), self.zero_s + start / self.rate * self.scale,
                               self.scale, self.clock_sigma_s)
