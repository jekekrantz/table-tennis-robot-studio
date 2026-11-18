import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.video_timing import (FrameTiming, _int_ns, display_to_encoded, encoded_to_display,
                                encoded_to_sensor, inspect_video, normalize_luma,
                                sensor_to_encoded, summarize)
from tools.sweep_camera_settings import run_operation


class VideoTimingTest(unittest.TestCase):
    def test_integer_nanoseconds_preserve_precision(self):
        self.assertEqual(_int_ns("900000001", "1/90000"), 10_000_000_011_111)

    def test_variable_pts_drop_and_duplicate_are_reported(self):
        frames = [FrameTiming(i, pts, None) for i, pts in enumerate([2_000_000_000, 2_033_333_333, 2_066_666_666, 2_133_333_333, 2_133_333_333])]
        result = summarize(frames)
        self.assertEqual(result["firstPtsNs"], 2_000_000_000)
        self.assertEqual(result["nonIncreasingIntervals"], 1)
        self.assertEqual(result["positiveIntervalMaxNs"], 66_666_667)
        self.assertEqual(result["estimatedDroppedFrames"], 1)

    def test_rotation_and_pixel_range_are_explicit(self):
        fake = {"streams": [{"codec_name": "h264", "width": 1920, "height": 1080, "pix_fmt": "yuv420p",
                              "color_range": "tv", "time_base": "1/1000",
                              "side_data_list": [{"rotation": 90}]}],
                "frames": [{"best_effort_timestamp": "1500", "pkt_duration": "33"},
                           {"best_effort_timestamp": "1534", "pkt_duration": "33"}]}
        with patch("tools.video_timing.subprocess.run") as run:
            run.return_value.stdout = json.dumps(fake)
            report = inspect_video(Path("sample.mp4"))
        self.assertEqual(report["stream"]["pixelRange"], "limited")
        self.assertEqual((report["stream"]["displayWidth"], report["stream"]["displayHeight"]), (1080, 1920))
        self.assertEqual(report["frames"][0]["pts_ns"], 1_500_000_000)
        self.assertEqual(report["summary"]["sensorMatching"], "unavailable")

    def test_coordinate_and_luma_round_trips(self):
        encoded = (631.25, 242.75)
        display = encoded_to_display(*encoded, 1920, 1080, 90)
        self.assertEqual(display_to_encoded(*display, 1920, 1080, 90), encoded)
        crop = (64.0, 32.0, 4000.0, 3000.0)
        sensor = encoded_to_sensor(*encoded, crop, (1920, 1080))
        self.assertAlmostEqual(sensor_to_encoded(*sensor, crop, (1920, 1080))[0], encoded[0])
        self.assertAlmostEqual(normalize_luma(16, "limited"), 0)
        self.assertAlmostEqual(normalize_luma(235, "limited"), 1)
        self.assertAlmostEqual(normalize_luma(255, "full"), 1)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
    def test_display_transform_matches_ffmpeg_autorotation(self):
        with tempfile.TemporaryDirectory() as temporary:
            original = str(Path(temporary) / "original.mp4")
            rotated = str(Path(temporary) / "rotated.mp4")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=1",
                            "-frames:v", "1", "-c:v", "mpeg4", "-threads", "1", original], check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-i", original, "-c", "copy", "-metadata:s:v:0", "rotate=90", rotated], check=True)
            def decode(auto):
                args = ["ffmpeg", "-v", "error"] + ([] if auto else ["-noautorotate"])
                return subprocess.check_output(args + ["-i", rotated, "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-threads", "1", "-"])
            raw, display = decode(False), decode(True)
            stream = inspect_video(Path(rotated))["stream"]
            for x, y in [(0,0), (63,0), (0,47), (27,19), (63,47)]:
                dx, dy = encoded_to_display(x, y, 64, 48, stream["rotationDeg"])
                offset = (dy * stream["displayWidth"] + dx) * 3
                self.assertEqual(raw[(y*64+x)*3:(y*64+x)*3+3], display[offset:offset+3])

    def test_sensor_mapping_uses_pixel_centers(self):
        # The single output pixel represents the center of a 4x2 sensor crop.
        self.assertEqual(encoded_to_sensor(0, 0, (10,20,4,2), (1,1)), (11.5,20.5))

    def test_host_harness_starts_then_polls_terminal_result(self):
        class FakeController:
            def __init__(self):
                self.states = iter([{"status":"running", "phase":"settling"},
                                    {"status":"complete", "phase":"complete", "result":{"captureId":"x"}}])
            def evaluate(self, expression, await_promise=True):
                if "startCameraSweepCase" in expression:
                    return {"accepted":True, "operationId":"op-1"}
                return next(self.states)
        self.assertEqual(run_operation(FakeController(), {"captureId":"x"}, poll_seconds=0)["captureId"], "x")


if __name__ == "__main__":
    unittest.main()
