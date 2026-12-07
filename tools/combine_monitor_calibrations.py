#!/usr/bin/env python3
"""Combine saved monitor-camera calibration sessions and recompute their models."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from types import SimpleNamespace

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import monitor_camera_calibration as calibration  # noqa: E402


def read_json(path):
    return json.loads(path.read_text())


def verify_dataset_integrity(root):
    """Verify files covered by a v1 dataset integrity manifest; leave legacy inputs untouched."""
    manifest_path = root / "dataset-integrity.json"
    if not manifest_path.is_file():
        return {"status":"legacy-unverified", "manifest":None,"filesChecked":0}
    manifest = read_json(manifest_path)
    if manifest.get("schema") != "monitor-camera-dataset-integrity/v1":
        raise ValueError(f"Unsupported dataset-integrity manifest in {root}.")
    entries=manifest.get("files")
    if not isinstance(entries,list):
        raise ValueError(f"Invalid files list in dataset integrity manifest {manifest_path}.")
    checked, total_bytes = 0, 0
    indexed_paths=set()
    for item in entries:
        if not isinstance(item,dict) or not isinstance(item.get("path"),str) or not item["path"]:
            raise ValueError(f"Invalid file entry in dataset integrity manifest {manifest_path}.")
        relative = Path(item["path"])
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError(f"Unsafe integrity path in {manifest_path}: {relative}")
        if relative.as_posix() in indexed_paths:
            raise ValueError(f"Duplicate integrity path in {manifest_path}: {relative}")
        indexed_paths.add(relative.as_posix())
        path = (root / relative).resolve()
        if root.resolve() not in path.parents:
            raise ValueError(f"Integrity file escapes its dataset: {relative}")
        if not path.is_file():
            raise ValueError(f"Dataset integrity check failed; missing {path}.")
        try:
            expected_size=int(item.get("bytes",-1))
        except (TypeError,ValueError):
            expected_size=-1
        if expected_size<0:
            raise ValueError(f"Invalid byte count in dataset integrity manifest for {relative}.")
        size = path.stat().st_size
        if size != expected_size:
            raise ValueError(f"Dataset integrity check failed; byte count changed for {path}.")
        expected_digest=item.get("sha256")
        if not isinstance(expected_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",expected_digest):
            raise ValueError(f"Invalid SHA-256 entry in dataset integrity manifest for {relative}.")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda:handle.read(1 << 20),b""):
                digest.update(chunk)
        if digest.hexdigest() != expected_digest:
            raise ValueError(f"Dataset integrity check failed; SHA-256 changed for {path}.")
        checked += 1
        total_bytes += size
    for path in root.rglob("*"):
        if not path.is_file() or path.resolve()==manifest_path.resolve() or path.name.endswith(".partial"):
            continue
        relative=path.relative_to(root).as_posix()
        if relative not in indexed_paths:
            raise ValueError(f"Dataset integrity check failed; unindexed input {path}.")
    return {"status":"verified", "manifest":str(manifest_path),
            "filesChecked":checked,"bytesChecked":total_bytes}


def metadata_signature(report):
    camera = report["cameraMetadata"]
    keys = ("cameraId", "physicalSizeMm", "pixelArraySize", "activeArray",
            "preCorrectionActiveArray", "focalLengthsMm", "intrinsicCalibration",
            "distortion", "sensorOrientationDeg")
    return (report["cameraId"], tuple((key, json.dumps(camera.get(key), sort_keys=True)) for key in keys))


def display_signature(display):
    geometry = display.get("geometry") or []
    return (display.get("name"), tuple(geometry[:2]), tuple(display.get("mm") or []), display.get("radiusMm"))


def require_compatible(reports, roots):
    first = reports[0]
    mode_reference = {}
    for report, root in zip(reports[1:], roots[1:]):
        if report.get("schema") != first.get("schema"):
            raise ValueError(f"Unsupported calibration schema in {root}.")
        if metadata_signature(report) != metadata_signature(first):
            raise ValueError(f"Camera identity or intrinsic metadata differs in {root}.")
        if display_signature(report.get("display") or {}) != display_signature(first.get("display") or {}):
            raise ValueError(f"Monitor geometry differs in {root}; sessions must use the same display geometry.")
    for report, root in zip(reports, roots):
        for mode, current in report.get("modes", {}).items():
            if mode not in calibration.MODES:
                continue
            reference = mode_reference.setdefault(mode, current)
            if reference.get("imageSize") != current.get("imageSize"):
                raise ValueError(f"Image dimensions differ for {mode} in {root}.")
            if calibration.signature(reference.get("profile") or {}) != calibration.signature(current.get("profile") or {}):
                raise ValueError(f"Camera crop, lens, or stabilization profile differs for {mode} in {root}.")
            fa = (reference.get("profile") or {}).get("focusDistanceDiopters")
            fb = (current.get("profile") or {}).get("focusDistanceDiopters")
            if fa is not None and fb is not None and abs(float(fa)-float(fb)) > .06:
                raise ValueError(f"Focus differs for {mode} in {root} ({fa} vs {fb} diopters).")


def swatches_from_target(path):
    """Recover the known gray square locations from the rendered target image."""
    image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if image is None:
        return []
    patches = []
    for level in calibration.PHOTOMETRIC_LEVELS:
        binary = (image == level).astype(np.uint8)
        count, _, stats, _ = cv2.connectedComponentsWithStats(binary, 8)
        for x, y, width, height, area in stats[1:count]:
            if 4 <= width <= 12 and 4 <= height <= 12 and width == height and area == width*height:
                patches.append({"x":int(x), "y":int(y), "width":int(width), "height":int(height), "level":int(level)})
    return sorted(patches, key=lambda patch: (patch["y"], patch["x"]))


def load_video_profile(sidecar, report_profile):
    state = sidecar.get("recordingState") or {}
    settings = state.get("appliedSettings") or {}
    applied = dict(settings)
    if not applied:
        return dict(report_profile)
    focus = applied.get("focusDistanceDiopters", report_profile.get("focusDistanceDiopters"))
    profile = calibration.tracking_metadata(sidecar, focus)
    profile.update({key: value for key, value in report_profile.items()
                    if key not in profile or profile.get(key) is None})
    summary = calibration.applied_exposure_summary(sidecar)
    if summary:
        profile.update({"exposureTimeNs":summary["exposureTimeNs"], "iso":summary["iso"],
                        "appliedExposureSummary":summary})
    return profile


def load_dataset(root, report, pose_offset):
    observations = {mode: [] for mode in calibration.MODES}
    dirs = sorted(root.glob("position-*-capture-*"))
    for folder in dirs:
        match = re.fullmatch(r"position-(\d+)-capture-(\d+)", folder.name)
        if not match:
            continue
        capture = int(match.group(2))
        target_path = root / f"target-{capture:02d}.png"
        for mode in calibration.MODES:
            points_path = folder / f"{mode}-points.npz"
            if not points_path.is_file():
                continue
            with np.load(points_path, allow_pickle=False) as data:
                stored_pose = int(np.asarray(data["pose"]).reshape(-1)[0])
                view = {"object":np.asarray(data["object"], dtype=np.float32),
                        "image":np.asarray(data["image"], dtype=np.float32),
                        "size":tuple(map(int, np.asarray(data["size"]).reshape(-1))),
                        "pose":pose_offset+stored_pose}
            mode_report = report["modes"][mode]
            profile = dict(mode_report.get("profile") or {})
            if mode == "720p240":
                video_files = sorted(folder.glob("*-720p240.mp4"))
                if video_files:
                    video_path = video_files[0]
                    sidecar_path = video_path.with_suffix(".json")
                    if sidecar_path.is_file():
                        try:
                            profile = load_video_profile(read_json(sidecar_path), profile)
                        except (ValueError, KeyError, TypeError) as error:
                            print(f"Warning: could not read tracking metadata {sidecar_path}: {error}", file=sys.stderr)
                    view.update({"videoPath":str(video_path), "targetPath":str(target_path)})
                    if target_path.is_file():
                        view["photometricPatches"] = swatches_from_target(target_path)
                    bracket_path = folder / "photometric-bracket.json"
                    if bracket_path.is_file():
                        try:
                            brackets = read_json(bracket_path)
                            view["photometricBrackets"] = [
                                {**item, "videoPath":str((folder / Path(item["videoPath"]).name))}
                                for item in brackets if item.get("videoPath")
                            ]
                        except (ValueError, KeyError, TypeError) as error:
                            print(f"Warning: could not read exposure bracket {bracket_path}: {error}", file=sys.stderr)
                    sequence_path = folder / "photometric-captures.json"
                    if sequence_path.is_file():
                        try:
                            sequence = read_json(sequence_path)
                            view["photometricCaptures"] = [
                                {**item,
                                 "videoPath":str(folder / Path(item["videoPath"]).name),
                                 "targetPath":str(folder / Path(item["targetPath"]).name),
                                 "losslessYuvPath":(str(folder / Path(item["losslessYuvPath"]).name)
                                                     if item.get("losslessYuvPath") else None),
                                 "rejectedYuvPath":(str(folder / Path(item["rejectedYuvPath"]).name)
                                                    if item.get("rejectedYuvPath") else None),
                                 "diagnosticVideoPath":(str(folder / Path(item["diagnosticVideoPath"]).name)
                                                        if item.get("diagnosticVideoPath") else None)}
                                for item in sequence.get("captures", [])
                            ]
                            if sequence.get("error"):
                                view["photometricCaptureError"] = sequence["error"]
                        except (ValueError, KeyError, TypeError) as error:
                            print(f"Warning: could not read photometric captures {sequence_path}: {error}", file=sys.stderr)
                    direct_sequence_path = folder / "direct-alignment-captures.json"
                    fast_exposure_path = folder / "fast-exposure-captures.json"
                    if fast_exposure_path.is_file():
                        exposure = read_json(fast_exposure_path)
                        view["fastExposureCaptures"] = [
                            {**item,
                             "videoPath":str(folder / Path(item["videoPath"]).name),
                             "targetPath":str(folder / Path(item["targetPath"]).name)}
                            for item in exposure.get("captures", [])
                        ]
                        if exposure.get("error"):
                            view["fastExposureCaptureError"] = exposure["error"]
                    if direct_sequence_path.is_file():
                        try:
                            sequence = read_json(direct_sequence_path)
                            target_dir = folder / "direct-alignment-targets"
                            view["directAlignmentCaptures"] = [
                                {**item,
                                 "videoPath":str(folder / Path(item["videoPath"]).name),
                                 "targetPath":str(target_dir / Path(item["targetPath"]).name),
                                 "losslessYuvPath":(str(folder / Path(item["losslessYuvPath"]).name)
                                                     if item.get("losslessYuvPath") else None),
                                 "rejectedYuvPath":(str(folder / Path(item["rejectedYuvPath"]).name)
                                                    if item.get("rejectedYuvPath") else None),
                                 "diagnosticVideoPath":(str(folder / Path(item["diagnosticVideoPath"]).name)
                                                        if item.get("diagnosticVideoPath") else None)}
                                for item in sequence.get("captures", [])
                            ]
                            target_manifest = target_dir / "patterns.json"
                            if target_manifest.is_file():
                                view["directAlignmentTargetManifest"] = read_json(target_manifest)
                            if sequence.get("error"):
                                view["directAlignmentCaptureError"] = sequence["error"]
                        except (ValueError, KeyError, TypeError) as error:
                            print(f"Warning: could not read direct-alignment captures {direct_sequence_path}: {error}",
                                  file=sys.stderr)
            else:
                still_path = folder / "still-operation.json"
                if still_path.is_file():
                    try:
                        operations = read_json(still_path)
                        applied = next((item.get("appliedSettings") for item in operations
                                        if item.get("appliedSettings")), None)
                        if applied and applied.get("focusDistanceDiopters") is not None:
                            profile["focusDistanceDiopters"] = applied["focusDistanceDiopters"]
                    except (ValueError, TypeError):
                        pass
                view["availableJpegSizes"] = mode_report.get("availableJpegSizes", [])
            view["profile"] = profile
            observations[mode].append(view)
    return observations


def combine(roots, output, photo_target=.5, video_target=.5):
    requested_roots = [path.expanduser().resolve() for path in roots]
    roots, reports = [], []
    lineage_stack=[]

    def add_source(candidate):
        candidate = candidate.expanduser().resolve()
        path = candidate / "calibration.json" if candidate.is_dir() else candidate
        if not path.is_file():
            raise ValueError(f"No calibration.json found at {path}.")
        path=path.resolve()
        if path in lineage_stack:
            chain=" -> ".join(str(item) for item in [*lineage_stack,path])
            raise ValueError(f"Combined calibration lineage contains a cycle: {chain}.")
        report = read_json(path)
        # A combined report is a reusable recipe over its original raw sessions.
        # Flatten it so adding one new capture set does not require re-listing all older ones.
        lineage = report.get("combinedFrom")
        if lineage:
            if not isinstance(lineage,list) or any(
                    not isinstance(item,dict) or not isinstance(item.get("path"),str) or not item["path"]
                    for item in lineage):
                raise ValueError(f"Invalid combinedFrom lineage entries in {path}.")
            lineage_stack.append(path)
            try:
                for item in lineage:
                    source_path=Path(item.get("path", ""))
                    if not source_path.is_absolute():
                        source_path=path.parent/source_path
                    add_source(source_path)
            finally:
                lineage_stack.pop()
            return
        source_root = path.parent
        if source_root in roots:
            return
        roots.append(source_root)
        reports.append(report)

    for root in requested_roots:
        add_source(root)
    if any(report.get("schema") != "monitor-camera-calibration/v1" for report in reports):
        raise ValueError("Only monitor-camera-calibration/v1 datasets are supported.")
    require_compatible(reports, roots)

    observations = {mode: [] for mode in calibration.MODES}
    pose_offset = 0
    counts = []
    for root, report in zip(roots, reports):
        integrity = verify_dataset_integrity(root)
        dataset_views = load_dataset(root, report, pose_offset)
        pose_ids = {view["pose"]-pose_offset for items in dataset_views.values() for view in items}
        positions = max(pose_ids, default=-1)+1+pose_offset
        for mode in calibration.MODES:
            observations[mode].extend(dataset_views[mode])
        counts.append({"path":str(root), "positions":len(pose_ids),"integrity":integrity,
                       "viewsByMode":{mode:len(dataset_views[mode]) for mode in calibration.MODES}})
        pose_offset = max(pose_offset, positions)

    if not any(observations.values()):
        raise ValueError("No saved point arrays were found in the selected datasets.")
    args = SimpleNamespace(photo_target=photo_target, video_target=video_target, radius_check=None,
                           source_dataset_ids=[str(root) for root in roots])
    result = calibration.calibration_bundle(observations, reports[0]["cameraMetadata"],
                                            reports[0]["display"], args, include_psf=True)
    result["combinedFrom"] = counts
    result["recomputedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    output = output.expanduser().resolve()
    if any(output==root or root in output.parents or output in root.parents for root in roots):
        raise ValueError("Choose a new output directory outside the source datasets.")
    output.mkdir(parents=True, exist_ok=False)
    calibration.externalize_calibration_model_sidecars(result,output)
    (output / "calibration.json").write_text(json.dumps(result, indent=2)+"\n")
    return output, result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", nargs="+", type=Path,
                        help="Session directories (or their calibration.json files).")
    parser.add_argument("--output", type=Path, help="New output directory; defaults to artifacts/monitor-calibration/combined-TIMESTAMP.")
    parser.add_argument("--photo-target", type=float, default=.5, help="Full-resolution held-out RMS target in pixels.")
    parser.add_argument("--video-target", type=float, default=.5, help="720p240 held-out RMS target in pixels.")
    args = parser.parse_args()
    if min(args.photo_target, args.video_target) <= 0 or not np.isfinite([args.photo_target,args.video_target]).all():
        parser.error("Accuracy targets must be finite and positive.")
    output = args.output or ROOT / "artifacts/monitor-calibration" / f"combined-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        output, report = combine(args.datasets, output, args.photo_target, args.video_target)
    except (OSError, ValueError, KeyError, TypeError, cv2.error) as error:
        parser.error(str(error))
    print(f"Combined calibration: {output / 'calibration.json'}")
    for mode, data in report["modes"].items():
        solution = data.get("solution") or {}
        print(f"{mode}: {data['positions']} positions, {data['views']} views; "
              f"fit RMS {solution.get('fitRmsPx', float('nan')):.3f}px; "
              f"held-out RMS {solution.get('worstHeldOutRmsPx', float('nan')):.3f}px")


if __name__ == "__main__":
    main()
