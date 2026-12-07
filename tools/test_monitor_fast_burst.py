from pathlib import Path

import cv2
import numpy as np

from tools.monitor_fast_burst import state_dwell_seconds, stable_target_windows, tag_target
from tools.prepare_monitor_alignment_dataset import _decode_video_window


def test_stable_windows_select_ten_middle_frames_and_reject_short_transitions():
    reads = [(index, 101) for index in range(0, 24, 2)]
    reads += [(index, 102) for index in range(24, 32, 2)]
    reads += [(index, 103) for index in range(32, 60, 2)]
    assert stable_target_windows(reads, [101, 102, 103]) == {101:[6, 16], 103:[40, 50]}
    assert stable_target_windows(reads, [103, 101]) == {103:[40, 50]}
    assert state_dwell_seconds(20) > state_dwell_seconds(10)


def test_stray_duplicate_tags_do_not_interrupt_the_ordered_sequence():
    reads = [(index, tag) for start, tag in [
        (100,103), (140,101), (180,102), (220,103), (260,104), (300,102),
    ] for index in range(start, start+28, 2)]
    assert stable_target_windows(reads, [101,102,103,104]) == {
        101:[148,158], 102:[188,198], 103:[228,238], 104:[268,278],
    }


def test_target_tags_are_repeated_in_the_exact_display_image():
    image = np.full((480, 800), 120, np.uint8)
    identifier, tagged = tag_target(image, 0)
    detector = cv2.aruco.ArucoDetector(cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_250))
    _, ids, _ = detector.detectMarkers(tagged)
    assert set(ids.ravel()) == {identifier}
    assert len(ids) == 12
    assert np.all(image == 120)


def test_decode_exact_tagged_frames_instead_of_sampling_whole_clip(tmp_path):
    clip = tmp_path / "source.avi"
    writer = cv2.VideoWriter(str(clip), cv2.VideoWriter_fourcc(*"FFV1"), 240, (64,48))
    assert writer.isOpened()
    try:
        for index in range(40):
            writer.write(np.full((48,64,3), index, np.uint8))
    finally:
        writer.release()
    decoded = _decode_video_window(Path(clip), 4, .25, .75, [20,30])
    assert [frame["frameIndex"] for frame in decoded["frames"]] == list(range(20,30))
    assert [int(frame["y"].mean()) for frame in decoded["frames"]] == list(range(20,30))
