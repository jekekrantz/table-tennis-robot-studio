#!/usr/bin/env python3
"""Measure variation across separately recorded 720p240 clips at one monitor pose."""
from __future__ import annotations

import argparse
from functools import lru_cache
import hashlib
from itertools import combinations
import json
from pathlib import Path

import cv2
import numpy as np

try:
    from .prepare_monitor_alignment_dataset import _decode_video_window
except ImportError:  # standalone tools entry point
    from prepare_monitor_alignment_dataset import _decode_video_window


GEOMETRY_PROFILE_FIELDS = (
    "highSpeedRecording", "fpsRange", "width", "height", "cropRegion",
    "distortionCorrectionMode", "rotateAndCrop", "videoStabilizationMode",
    "opticalStabilizationMode",
)


@lru_cache(maxsize=256)
def file_sha256(path, size, modified_ns):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified_path(directory, value, expected_sha=None):
    if not value:
        raise ValueError("A repeat source path is missing.")
    path = (directory / value).resolve()
    if not path.is_file():
        raise ValueError(f"Missing repeat source {path}.")
    if expected_sha:
        stat = path.stat()
        if file_sha256(path, stat.st_size, stat.st_mtime_ns) != expected_sha:
            raise ValueError(f"Repeat source checksum mismatch: {path}.")
    return path


def marker_observations(path):
    with np.load(path, allow_pickle=False) as data:
        objects = np.asarray(data["object"])
        points = np.asarray(data["image"],dtype=np.float64).reshape(-1,2)
    if objects.shape != (len(points),3) or not np.isfinite(objects).all() or not np.isfinite(points).all():
        raise ValueError(f"Invalid marker points in {path}.")
    pairs = {tuple(obj): point for obj,point in zip(objects,points)}
    if len(pairs) != len(points):
        raise ValueError(f"Duplicate marker object points in {path}.")
    return pairs


def compare_markers(first, second):
    shared = set(first) & set(second)
    if not shared:
        return {"sharedCorners":0}
    delta = np.stack([second[key]-first[key] for key in sorted(shared)])
    shift = np.median(delta,axis=0)
    return {
        "sharedCorners":len(shared),
        "rawRadialRmsPx":float(np.sqrt(np.mean(np.sum(delta**2,axis=1)))),
        "medianShiftXYpx":shift.tolist(),
        "perAxisRmsAfterMedianShiftPx":np.sqrt(np.mean((delta-shift)**2,axis=0)).tolist(),
    }


def read_group(manifest_path):
    directory = manifest_path.parent
    group = json.loads(manifest_path.read_text())
    if group.get("schema") != "monitor-same-pose-repeats/v1" or group.get("status") != "captured":
        raise ValueError("Expected a complete monitor-same-pose-repeats/v1 group.")
    requested = group["requestedProfile"]
    if tuple(requested[k] for k in ("width","height","fps")) != (1280,720,240):
        raise ValueError("This evaluator requires a requested 1280×720 at 240 fps group.")
    rows = sorted(group["repeats"],key=lambda row:row["repeatIndex"])
    if len(rows) < 2 or [row["repeatIndex"] for row in rows] != list(range(1,group["repeatCount"]+1)):
        raise ValueError("Repeat indexes must be contiguous and match the requested group count.")
    profile = rows[0]["profile"]
    focus = [row["profile"].get("focusDistanceDiopters") for row in rows]
    if any(value is None or not np.isfinite(value) for value in focus) or max(focus)-min(focus) > .06:
        raise ValueError("Applied focus across analyzed repeats must agree within 0.06 diopters.")
    videos, markers, captures = [], [], []
    clip_digests, marker_target_digests = set(), set()
    for row in rows:
        other = row["profile"]
        if any(other.get(k) != profile.get(k) for k in GEOMETRY_PROFILE_FIELDS):
            raise ValueError("Repeat camera geometry profiles differ.")
        if any(other.get(k) != profile.get(k) for k in ("exposureTimeNs","iso")):
            raise ValueError("Repeat nominal exposure/ISO profiles differ.")
        video = verified_path(directory,row["videoPath"],row.get("videoSha256"))
        stat = video.stat()
        digest = file_sha256(video,stat.st_size,stat.st_mtime_ns)
        if digest in clip_digests:
            raise ValueError("Repeats reuse the same encoded clip.")
        clip_digests.add(digest)
        videos.append(video)
        markers.append(marker_observations(verified_path(directory,row["markerPointsPath"])))
        marker_target = verified_path(directory,row["markerTargetPath"],row.get("markerTargetSha256"))
        stat = marker_target.stat()
        marker_target_digests.add(file_sha256(marker_target,stat.st_size,stat.st_mtime_ns))
        targets = {}
        for capture in row["directAlignmentCaptures"]:
            key = capture.get("target") or capture.get("id")
            if not key or key in targets:
                raise ValueError("A repeat is missing target IDs or contains duplicates.")
            if verified_path(directory,capture["videoPath"]) != video:
                raise ValueError("A target window does not belong to its own repeat clip.")
            if not capture.get("targetSha256"):
                raise ValueError("Target image checksum is required.")
            verified_path(directory,capture["targetPath"],capture["targetSha256"])
            targets[key] = capture
        captures.append(targets)
    if len(marker_target_digests) != 1:
        raise ValueError("The repeats do not share an identical marker target.")
    return group, videos, markers, captures, focus


def compute(manifest_path, output_path, mask_path=None, reference_directory=None):
    group, videos, markers, captures, focus = read_group(manifest_path)
    shared = set.intersection(*(set(targets) for targets in captures))
    if not shared:
        raise ValueError("No direct target occurs in every repeat.")
    if mask_path:
        mask_image = cv2.imread(str(mask_path), cv2.IMREAD_GRAYSCALE)
        if mask_image is None or mask_image.shape != (720,1280):
            raise ValueError("The frozen scoring mask must measure 1280×720.")
        support = mask_image > 0
    else:
        support = np.ones((720,1280),dtype=bool)
    if reference_directory:
        reference_directory.mkdir(parents=True,exist_ok=True)
    by_target = {}
    for key in sorted(shared):
        rows = [targets[key] for targets in captures]
        if len({row["targetSha256"] for row in rows}) != 1:
            raise ValueError(f"Repeated target image differs for {key}.")
        average = []
        valid = support.copy()
        windows = []
        for video,row in zip(videos,rows):
            window = row["frameWindow"]
            decoded = _decode_video_window(video,10,0,1,window)
            frames = np.stack([frame["y"] for frame in decoded["frames"]])
            if frames.shape[1:] != (720,1280) or not np.isclose(decoded["fps"],240.,atol=.5,rtol=0.):
                raise ValueError(f"Invalid encoded mode for {video}.")
            if len(frames) != window[1]-window[0]:
                raise ValueError(f"Only {len(frames)} frames decoded from {video} for target {key}.")
            average.append(frames.mean(axis=0,dtype=np.float32))
            valid &= ((frames > 0) & (frames < 255)).all(axis=0)
            windows.append(window)
        if not valid.any():
            raise ValueError(f"No valid unclipped shared pixels for target {key}.")
        clip_means = np.stack(average)
        reference = clip_means.mean(axis=0)
        repeat_variance = clip_means.var(axis=0,ddof=1,dtype=np.float64)
        reference_variance = repeat_variance/len(videos)
        row = {
            "targetSha256":rows[0]["targetSha256"], "frameWindows":windows,
            "samples":int(valid.sum()),
            "burstAverageRepeatRmsCode":float(np.sqrt(np.mean(repeat_variance[valid]))),
            "averageReferenceUncertaintyRmsCode":float(np.sqrt(np.mean(reference_variance[valid]))),
        }
        if reference_directory:
            path = reference_directory/f"target-{len(by_target)+1:03d}.npz"
            np.savez_compressed(path,referenceMean=reference,referenceVariance=reference_variance,
                                repeatVariance=repeat_variance,valid=valid)
            row["arrayPath"] = str(path.resolve())
        by_target[key] = row
    report = {
        "schema":"monitor-repeat-group-analysis/v1",
        "sourceManifest":str(manifest_path.resolve()), "pose":group["pose"],
        "repeatCount":len(videos), "focusDiopters":focus, "scoringMask":str(mask_path) if mask_path else None,
        "clockLinkage":[row.get("frameMetadataClockLinkage") for row in sorted(
            group["repeats"],key=lambda row:row["repeatIndex"])],
        "excludedTargetsNotPresentInEveryRepeat":sorted(set.union(*(set(t) for t in captures))-shared),
        "markerPairs":[{
            "repeatIndices":[i+1,j+1], **compare_markers(markers[i],markers[j])
        } for i,j in combinations(range(len(markers)),2)],
        "targets":by_target,
        "limitations":[
            "Unbiased sample variance across burst means includes focus, pose, illumination and ISP differences.",
            "Dividing its variance by the repeat count estimates reference-mean variance assuming independent repeats of a shared underlying image.",
            "Marker differences are screen-target repeatability and cannot establish surveyed geometry accuracy.",
            "This report does not verify sensor-to-encoded-frame clock linkage or score model predictions.",
            "Supply a frozen geometry scoring mask before using a reference in model comparison.",
        ],
    }
    output_path.parent.mkdir(parents=True,exist_ok=True)
    output_path.write_text(json.dumps(report,indent=2)+"\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest",type=Path)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--scoring-mask",type=Path)
    parser.add_argument("--reference-directory",type=Path)
    args = parser.parse_args()
    report = compute(args.manifest.resolve(), args.output, args.scoring_mask, args.reference_directory)
    print(f"Analyzed {report['repeatCount']} independent clips and {len(report['targets'])} shared targets.")


if __name__ == "__main__":
    main()
