#!/usr/bin/env python3
"""Estimate effective 720p240 capture-chain blur from a monitor session."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import combine_monitor_calibrations as combine  # noqa: E402
import monitor_camera_calibration as calibration  # noqa: E402


def estimate(session: Path, mode: str = "720p240") -> dict:
    session = session.expanduser().resolve()
    report_path = session / "calibration.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"No calibration.json was found in {session}.")
    report = combine.read_json(report_path)
    mode_report = report.get("modes", {}).get(mode)
    if not mode_report:
        raise ValueError(f"The session has no {mode} camera mode.")
    solution = mode_report.get("solution") or {}
    if "cameraMatrix" not in solution:
        raise ValueError(f"The session has no fitted camera model for {mode}.")
    views = combine.load_dataset(session, report, 0).get(mode, [])
    if not views:
        raise ValueError(f"The session has no saved {mode} marker observations.")
    return calibration.estimate_effective_psf(views, solution)


def plot_estimate(result: dict, output: Path) -> None:
    cache_dir = output.parent / ".mpl-cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("MPLCONFIGDIR", str(cache_dir))
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    poses = result.get("poseEstimates", [])
    if not poses:
        return
    x_by_group = {item["groupId"]: index for index, item in enumerate(poses)}
    fig, axis = plt.subplots(figsize=(10.5, 5.2), constrained_layout=True)
    interval = result.get("poseBootstrap95PercentIntervalSigmaPx")
    if interval:
        axis.axhspan(interval[0], interval[1], color="#54A24B", alpha=.13,
                     label="95% physical-pose bootstrap interval")
    seen_by_pose = {}
    for item in result.get("viewEstimates", []):
        group_id = (f"pose:{item['pose']}" if item.get("pose") is not None
                    else None)
        if group_id not in x_by_group:
            continue
        index = x_by_group[group_id]
        clips = max(1, int(poses[index].get("clipCount", 1)))
        clip_index = seen_by_pose.get(group_id, 0)
        seen_by_pose[group_id] = clip_index + 1
        jitter = (clip_index - (clips - 1) / 2) * .10
        axis.scatter(index + jitter, item["sigmaPx"], color="#4C78A8", alpha=.72,
                     s=35, zorder=3,
                     label="Per-clip estimate" if index == 0 and clip_index == 0 else None)
    pose_x = list(range(len(poses)))
    pose_y = [item["sigmaPx"] for item in poses]
    axis.plot(pose_x, pose_y, "D-", color="#F58518", markersize=5,
              label="Physical-pose median", zorder=4)
    axis.axhline(result["sigmaPx"], color="#54A24B", linestyle="--",
                 label=f"Pose-balanced median {result['sigmaPx']:.3f} px")
    axis.set(title="Marker-patch effective PSF by physical pose",
             xlabel="Physical pose (sorted order)",
             ylabel="Equivalent isotropic Gaussian sigma (px)")
    axis.set_xticks(pose_x, [str(index + 1) for index in pose_x])
    axis.grid(True, alpha=.25)
    axis.legend(loc="best", frameon=False)
    fig.savefig(output, dpi=150)
    plt.close(fig)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=Path, help="Raw monitor-calibration session directory.")
    parser.add_argument("--mode", choices=("720p240",), default="720p240")
    parser.add_argument("--output", type=Path,
                        default=Path("/tmp/monitor-effective-psf.json"))
    args = parser.parse_args()
    try:
        result = estimate(args.session, args.mode)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    output = args.output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2) + "\n")
    plot_path = output.with_suffix(".png")
    plot_estimate(result, plot_path)
    print(f"Effective PSF estimate: {output}")
    if result.get("status") == "estimated":
        print(f"Pose summary chart: {plot_path}")
    if result.get("status") == "estimated":
        print(f"sigma {result['sigmaPx']:.3f}px; FWHM {result['fwhmPx']:.3f}px; "
              f"{result['sourceClipCount']} clips, {result['features']} marker patches")
    else:
        print(f"unavailable: {result.get('reason', 'no estimate')}")


if __name__ == "__main__":
    main()
