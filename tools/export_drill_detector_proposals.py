"""Export signed per-frame detector candidates without temporal association."""
import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path

from tools.analyze_drill_dataset import load_recording, scan


def export_run(task):
    source, analysis = task
    recording = load_recording(source)
    windows = scan(recording, None, signed=True)
    shots = []
    frame_count = candidate_count = 0
    for number, window in enumerate(windows, start=1):
        frames = []
        for frame, candidates in window:
            values = [dict(xPx=x, yPx=y, widthPx=width, heightPx=height,
                           areaPx=area, strength=strength)
                      for x, y, width, height, area, strength in candidates]
            frames.append({"frame": int(frame), "candidates": values})
            candidate_count += len(values)
        frame_count += len(frames)
        shots.append({"number": number, "frames": frames})
    report = {
        "schema": "table-tennis-robot-studio/detector-proposals/v1",
        "run": source.name,
        "proposalMode": "paired-signed-v2",
        "shots": shots,
    }
    (analysis / "candidate-proposals.json").write_text(
        json.dumps(report, separators=(",", ":"), allow_nan=False) + "\n"
    )
    return source.name, frame_count, candidate_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("analysis", type=Path)
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if not 1 <= args.workers <= 12:
        parser.error("workers must be between 1 and 12")
    tasks = [(source, args.analysis / source.name)
             for source in sorted(args.dataset.glob("drill-run-*")) if source.is_dir()]
    if not tasks:
        parser.error("No native drill recordings found")
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        for result in pool.map(export_run, tasks):
            print(*result, flush=True)


if __name__ == "__main__":
    main()
