#!/usr/bin/env python3

import json
import tempfile
import unittest
from pathlib import Path

from tools.sweep_camera_settings import build_cases, summarize_case, write_summary


CAMERA = {
    "cameraId": "0",
    "manualSensor": False,
    "aeCompensationRange": {"lower": -20, "upper": 20},
    "exposureTimeRangeNs": {"lower": 54_660, "upper": 250_000_000},
    "sensitivityIsoRange": {"lower": 40, "upper": 4000},
    "videoOutputs": [
        {"width": 3840, "height": 2160, "maximumFps": 30.0000003},
        {"width": 1920, "height": 1080, "maximumFps": 30.0000003},
        {"width": 1280, "height": 720, "maximumFps": 30.0000003},
    ],
    "highSpeedVideoProfiles": [
        {"width": 1280, "height": 720, "fpsRanges": [{"lower": 30, "upper": 240}, {"lower": 240, "upper": 240}]},
    ],
}


class CameraSweepTest(unittest.TestCase):
    def test_build_cases_covers_normal_manual_and_high_speed(self):
        cases = build_cases(CAMERA)
        self.assertTrue(any(case["width"] == 3840 and not case["highSpeed"] for case in cases))
        self.assertTrue(any(case["manual"] and case["exposureTimeUs"] == 1000 and case["iso"] == 4000 for case in cases))
        self.assertTrue(any(case["highSpeed"] and case["fps"] == 240 for case in cases))
        self.assertTrue(any(case["highSpeed"] and case["manual"] and case["exposureTimeUs"] == 1000 for case in cases))
        self.assertEqual({case["aeCompensation"] for case in cases if not case["manual"]}, {0, -10, -20})

    def test_quick_plan_is_small(self):
        cases = build_cases(CAMERA, quick=True)
        self.assertEqual(len(cases), 7)
        self.assertEqual(sum(case["highSpeed"] for case in cases), 3)

    def test_summary_uses_applied_results(self):
        payload = {
            "captureId": "camera-sweep-test-01",
            "status": "complete",
            "requested": {"width": 1920, "height": 1080, "fps": 30, "manual": True, "exposureTimeUs": 1000, "iso": 3200},
            "frameMetadata": {
                "layout": ["sensorTimestampNs", "exposureTimeNs", "iso", "frameDurationNs"],
                "frames": [
                    [1_000_000_000, 20_002_000, 162, 33_350_000],
                    [1_033_350_000, 20_002_000, 160, 33_350_000],
                ],
                "analysisLayout": ["meanY", "clippedFraction"],
                "analysisFrames": [[80, .01], [82, .02]],
            },
        }
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "camera-sweep-test-01.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            summary = summarize_case(path)
            self.assertEqual(summary["exposureUsMedian"], 20_002)
            self.assertEqual(summary["manualResult"], "ignored-or-clamped")
            self.assertAlmostEqual(summary["sampledResultFps"], 29.985, places=2)
            results = write_summary(Path(temporary))
            self.assertEqual(len(results), 1)
            self.assertTrue((Path(temporary) / "camera-sweep-summary.csv").is_file())


if __name__ == "__main__":
    unittest.main()
