"""Identify steady target windows inside a continuous 240 fps capture."""

from itertools import groupby
import math
import subprocess

import cv2
import numpy as np


DEFAULT_FRAMES_PER_TARGET = 10
MARKER_DWELL_SECONDS = .40
MARKER_CLIP_SECONDS = MARKER_DWELL_SECONDS - .10
TRANSITION_GUARD_FRAMES = 4
TAG_DICTIONARY = cv2.aruco.DICT_4X4_250
FIRST_TAG_ID = 101


def state_dwell_seconds(frames_per_target):
    # Round up to full refreshes of a 60 Hz monitor, with allowance for
    # encoded frames overlapping display transitions and tag sampling.
    return math.ceil((frames_per_target + 12) / 4) / 60


def tag_target(image, index):
    """Repeat one identity tag across the raster so partially visible targets can be read."""
    identifier = FIRST_TAG_ID + index
    dictionary = cv2.aruco.getPredefinedDictionary(TAG_DICTIONARY)
    tagged = image.copy()
    height, width = tagged.shape[:2]
    cell = max(2, round(height * .012))
    size = 6 * cell
    tag = cv2.aruco.generateImageMarker(dictionary, identifier, size)
    if tagged.ndim == 3:
        tag = cv2.cvtColor(tag, cv2.COLOR_GRAY2BGR)
    for cy in (.20, .50, .80):
        for cx in (.15, .38, .62, .85):
            x, y = round(cx * width) - size // 2, round(cy * height) - size // 2
            tagged[y-cell:y+size+cell, x-cell:x+size+cell] = 235
            tagged[y:y+size, x:x+size] = tag
    return identifier, tagged


def stable_target_windows(detections, expected_ids, stride=2, frames_per_target=DEFAULT_FRAMES_PER_TARGET):
    """Keep the best ordered sequence of stable reads, ignoring duplicate and stray tags."""
    ordinal = {identifier: index for index, identifier in enumerate(expected_ids)}
    candidates = []
    for identifier, rows in groupby(detections, key=lambda row: row[1]):
        indices = [index for index, _ in rows]
        if identifier not in ordinal:
            continue
        splits = np.split(indices, np.where(np.diff(indices) > stride)[0] + 1)
        for run in splits:
            first = int(run[0]) + TRANSITION_GUARD_FRAMES
            last = int(run[-1]) + 1 - TRANSITION_GUARD_FRAMES
            if last - first < frames_per_target:
                continue
            start = (first + last - frames_per_target) // 2
            candidates.append((identifier, start, last-first))

    # A marker panel, motion, or a changing display can produce an extra
    # read of an otherwise valid tag. Prefer the sequence with the most
    # distinct planned states, then the strongest sustained reads.
    chains = []
    for index, (identifier, start, support) in enumerate(candidates):
        previous = [
            chains[prior] for prior, (prior_id, prior_start, _) in enumerate(candidates[:index])
            if ordinal[prior_id] < ordinal[identifier] and prior_start + frames_per_target <= start
        ]
        length, confidence, chain = max(previous, key=lambda entry: entry[:2], default=(0, 0, []))
        chains.append((length+1, confidence+min(support, frames_per_target*2), chain+[(identifier,start)]))
    _, _, best = max(chains, key=lambda entry: entry[:2], default=(0, 0, []))
    return {identifier:[start,start+frames_per_target] for identifier,start in best}


def read_target_windows(path, expected_ids, stride=2, frames_per_target=DEFAULT_FRAMES_PER_TARGET):
    dictionary = cv2.aruco.getPredefinedDictionary(TAG_DICTIONARY)
    detector = cv2.aruco.ArucoDetector(dictionary)
    stream = cv2.VideoCapture(str(path))
    stream.set(cv2.CAP_PROP_ORIENTATION_AUTO, 0)
    if not stream.isOpened():
        raise ValueError(f"Could not open fast pose recording {path}.")
    detections = []
    expected_id_set = set(expected_ids)
    try:
        fps = stream.get(cv2.CAP_PROP_FPS)
        first_target_frame = int(fps * MARKER_CLIP_SECONDS) if math.isfinite(fps) else 0
        index = 0
        while stream.grab():
            if index >= first_target_frame and index % stride == 0:
                ok, image = stream.retrieve()
                if ok:
                    _, raw_ids, _ = detector.detectMarkers(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY))
                    ids = set() if raw_ids is None else set(map(int, raw_ids.ravel())) & expected_id_set
                    detections.append((index, next(iter(ids)) if len(ids) == 1 else None))
            index += 1
    finally:
        stream.release()
    return stable_target_windows(detections, expected_ids, stride, frames_per_target)


def save_marker_clip(source, destination):
    """Retain the leading marker state as H.264 without re-encoding its pixels."""
    # End before the first display change even if the encoder starts one monitor
    # refresh after Camera2 reports that its repeating burst is active.
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(source),
                    "-t", str(MARKER_CLIP_SECONDS), "-map", "0:v:0",
                    "-c:v", "copy", str(destination)], check=True, timeout=15)
