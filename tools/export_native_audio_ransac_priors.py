"""Export timestamp-aligned native audio candidates for phone-only RANSAC."""
import argparse
from pathlib import Path

from tools.analyze_drill_dataset import load_recording
from tools.drill_workspace import read_json, write_json
from tools.trajectory_impact_audio import RecordingAudio


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("recordings", type=Path)
    parser.add_argument("analysis", type=Path)
    args = parser.parse_args()
    for source in sorted(args.recordings.glob("drill-run-*")):
        folder = args.analysis / source.name
        recording = load_recording(source)
        audio = RecordingAudio.from_native(recording)
        report = {"schema": "table-tennis-robot-studio/audio-impact-proposals/v1",
                  "wavZeroCameraSeconds": audio.zero_s,
                  "wavSecondsScale": audio.scale,
                  "clockSigmaMs": 1000 * audio.clock_sigma_s,
                  "shots": []}
        for shot in recording.shots:
            fire = float(shot["robotEventSeconds"])
            proposals = audio.infer((fire - .27, fire + .97))
            if proposals is None:
                report["shots"].append({"number": shot["number"], "initial": [], "candidates": [],
                                        "windowWavZeroCameraSeconds": audio.zero_s,
                                        "finalPoolSize": 0, "accepted": None})
                continue
            initial = list(proposals.result["audio_candidates"])
            response = proposals.score_range()
            report["shots"].append({"number": shot["number"], "initial": initial,
                                    "candidates": initial,
                                    "response": response,
                                    "windowWavZeroCameraSeconds": proposals.zero_s,
                                    "finalPoolSize": len(initial), "accepted": None,
                                    "audioCounts": {key: proposals.result[key] for key in
                                                    ("raw_energy_candidates", "raw_wavefront_candidates",
                                                     "total_acoustic_pool", "cnn_candidates_evaluated")}})
        write_json(folder / "audio-impact-proposals.json", report)
        count = sum(len(shot["initial"]) for shot in report["shots"])
        print(source.name, "shots", len(report["shots"]), "audio cues", count,
              "clock sigma ms", round(report["clockSigmaMs"], 2), flush=True)


if __name__ == "__main__":
    main()
