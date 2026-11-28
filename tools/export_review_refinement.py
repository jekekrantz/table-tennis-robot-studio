"""Attach archived RANSAC passes to the legacy 40-shot review recordings."""
import argparse
from pathlib import Path

from tools.drill_workspace import read_json, write_json


def snapshot(entry, label):
    return {
        "label": label,
        "path": [[p["frame"], p["x"], p["y"]] for p in entry["path"]],
        "world": [[p["frame"], *p["positionM"]] for p in entry["path"]],
        "rmsPx": entry["rmsPx"],
        "inliers": entry["inliers"],
        "gatePx": entry["inlierGatePx"],
        **{key: entry[key] for key in ("sigmaPx", "fullWeightSigmas", "laplaceTailScale")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ransac", type=Path)
    parser.add_argument("recordings", type=Path)
    parser.add_argument("analysis", type=Path)
    args = parser.parse_args()
    shots = {int(shot["shot"].rsplit("-", 1)[1]): shot for shot in read_json(args.ransac)}
    for folder in sorted(args.recordings.glob("drill-run-*")):
        manifest = read_json(folder / f"{folder.name}-manifest.json")
        solutions = shots[manifest["legacyShot"]]["trajectories"]
        if not solutions:
            continue
        winner = solutions[0]
        stages = [snapshot(row, f"RANSAC refinement pass {row['iteration']+1}")
                  for row in winner.get("iterations", [])]
        stages.append(snapshot(winner, "Ranked RANSAC result"))
        target = args.analysis / folder.name / "refinement"
        target.mkdir(exist_ok=True)
        write_json(target / "1.json", stages)


if __name__ == "__main__":
    main()
