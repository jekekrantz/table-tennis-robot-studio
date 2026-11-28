"""Create soft audio-time priors for the legacy synchronized 40-shot set.

The legacy capture exported WAV samples without hardware timestamp anchors.
We therefore estimate one common WAV-to-camera offset from the other fitted
recordings (leave-one-recording-out for each prior).  The estimate is a
convenience for soft scoring, not an independent audio clock calibration.
"""
import argparse
import json
from pathlib import Path

import numpy as np
from scipy.io import wavfile

from tools.drill_workspace import read_json, write_json
from tools.trajectory_impact_audio import engine

SOUND_SPEED_M_S = 343.0


def load_float_wav(path):
    rate, samples = wavfile.read(path)
    if samples.ndim > 1:
        samples = samples.astype(np.float32).mean(axis=1)
    if np.issubdtype(samples.dtype, np.integer):
        info = np.iinfo(samples.dtype)
        scale = max(abs(info.min), abs(info.max))
        samples = samples.astype(np.float32) / scale
    else:
        samples = samples.astype(np.float32)
    if rate != 48000:
        raise ValueError(f"Expected 48 kHz audio in {path}, got {rate} Hz")
    return samples


def infer_one(recording, analysis):
    trajectory_path = analysis / "trajectories.json"
    if not trajectory_path.is_file():
        return None
    trajectory = read_json(trajectory_path)
    shot = next((row for row in trajectory.get("shots", [])
                 if row.get("status") == "table_bounce" and row.get("impact")), None)
    if shot is None:
        return None
    camera = read_json(analysis / "camera.json")
    center = np.asarray(camera["cameraCenterM"], dtype=float)
    impact = shot["impact"]
    point = np.asarray(impact["positionM"], dtype=float)
    arrival_camera_s = float(impact["seconds"] + np.linalg.norm(point - center) / SOUND_SPEED_M_S)
    wav_path = next(iter(recording.glob("*.wav")), None)
    if wav_path is None:
        return None
    result = engine().infer(load_float_wav(wav_path))
    candidates = result["audio_candidates"]
    if not candidates:
        return None
    # Top CNN candidates are usually already ranked. For clock-offset fitting,
    # choose the strongest candidate that falls within a deliberately broad
    # 120 ms window of the image-fitted acoustic arrival at zero offset.
    plausible = [c for c in candidates
                 if abs(c["microphone_time_ms"] * .001 - arrival_camera_s) <= .120]
    if not plausible:
        return {"recording": recording.name, "arrivalCameraSeconds": arrival_camera_s,
                "impactCameraSeconds": float(impact["seconds"]), "candidates": candidates,
                "counts": result, "offsetSampleSeconds": None}
    cue = max(plausible, key=lambda c: (c.get("cnn_impact_score", 0.),
                                       c.get("ranking_score", 0.)))
    offset = arrival_camera_s - cue["microphone_time_ms"] * .001
    return {"recording": recording.name, "arrivalCameraSeconds": arrival_camera_s,
            "impactCameraSeconds": float(impact["seconds"]), "candidates": candidates,
            "counts": {k: result[k] for k in ("raw_energy_candidates", "raw_wavefront_candidates",
                                                "total_acoustic_pool", "cnn_candidates_evaluated")},
            "offsetSampleSeconds": float(offset), "offsetCueMs": float(cue["microphone_time_ms"]),
            "offsetCueScore": float(cue.get("cnn_impact_score", 0.))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path)
    parser.add_argument("analysis", type=Path)
    args = parser.parse_args()
    inferred = []
    for recording in sorted(args.recordings.glob("drill-run-*")):
        row = infer_one(recording, args.analysis / recording.name)
        if row is not None:
            inferred.append(row)
            print(f"Audio proposals {recording.name}: "
                  f"{len(row['candidates'])} retained, "
                  f"offset sample {row.get('offsetSampleSeconds')}", flush=True)

    offsets = np.asarray([row["offsetSampleSeconds"] for row in inferred
                          if row.get("offsetSampleSeconds") is not None], dtype=float)
    if len(offsets) < 8:
        raise SystemExit(f"Need at least 8 image/audio matches to estimate a shared offset; found {len(offsets)}")
    center = float(np.median(offsets))
    mad = float(np.median(np.abs(offsets - center)))
    # A modest floor accounts for unmeasured microphone position and the
    # package's uncalibrated onset timestamp. The robust spread absorbs
    # run-to-run start jitter and occasional wrong top audio candidates.
    clock_sigma_ms = max(7.0, 1.4826 * mad * 1000.)
    output_rows = []
    for row in inferred:
        if row.get("offsetSampleSeconds") is None:
            continue
        others = offsets
        others = np.delete(others, np.flatnonzero(offsets == row["offsetSampleSeconds"])[0])
        loo_offset = float(np.median(others)) if len(others) else center
        analysis_dir = args.analysis / row["recording"]
        report = {
            "schema": "table-tennis-robot-studio/audio-impact-proposals/v1",
            "wavSecondsScale": 1.0,
            "clockSigmaMs": clock_sigma_ms,
            "offsetSource": "leave-one-recording-out median against image-fitted impact arrivals; not independent clock ground truth",
            "offsetFit": {"recordings": int(len(offsets)), "medianOffsetSeconds": center,
                          "madSeconds": mad, "looOffsetSeconds": loo_offset,
                          "thisRecordingOffsetSampleSeconds": row["offsetSampleSeconds"]},
            "shots": [{"number": 1, "windowWavZeroCameraSeconds": loo_offset,
                       "initial": row["candidates"], "audioCounts": row["counts"],
                       "candidateOffsetCueMs": row["offsetCueMs"],
                       "candidateOffsetCueScore": row["offsetCueScore"]}],
        }
        write_json(analysis_dir / "audio-impact-proposals.json", report)
        output_rows.append({"recording": row["recording"], "candidates": row["candidates"],
                            "impactCameraSeconds": row["impactCameraSeconds"],
                            "arrivalCameraSeconds": row["arrivalCameraSeconds"],
                            "offsetSampleSeconds": row["offsetSampleSeconds"],
                            "looOffsetSeconds": loo_offset})
    summary = {"schema": "table-tennis-robot-studio/legacy-audio-prior-fit/v1",
               "recordings": len(offsets), "medianOffsetSeconds": center,
               "madOffsetMs": mad * 1000., "clockSigmaMs": clock_sigma_ms,
               "offsetSamplesSeconds": offsets.tolist(), "perRecording": output_rows,
               "warning": "Audio clock offset was cross-fitted against current image trajectories. Audio scores are soft priors and not an independent impact-time validation."}
    write_json(args.analysis / "legacy40-audio-prior-summary.json", summary)
    print(json.dumps({k: summary[k] for k in ("recordings", "medianOffsetSeconds", "madOffsetMs", "clockSigmaMs")}))


if __name__ == "__main__":
    main()
