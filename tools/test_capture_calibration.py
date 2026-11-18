import hashlib
import json
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path

from tools.capture_calibration import capture_profile, valid_probe, wait_for_capture, sift_sanity


class CalibrationCaptureTest(unittest.TestCase):
    def setUp(self):
        self.camera = {"cameraId":"0", "sensorOrientationDeg":90, "activeArray":[0,0,4000,3000]}
        self.capture = {"width":3840, "height":2160, "appliedSettings":{
            "physicalCameraId":None, "sessionType":"jpeg-still-only", "focusDistanceDiopters":.14,
            "focalLengthMm":4.65, "activeArray":[0,0,4000,3000], "cropRegion":[0,0,4000,3000],
            "zoomRatio":1, "videoStabilizationMode":0, "opticalStabilizationMode":0,
            "distortionCorrectionMode":0, "rotateAndCrop":0,
            "requestedStill":{"jpegOrientationDeg":270}}}

    def test_profile_hash_covers_geometry_focus_and_session(self):
        profile = capture_profile(self.camera, self.capture)
        payload = {key:value for key,value in profile.items() if key != "configurationHash"}
        expected = hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(profile["configurationHash"], expected)
        changed = json.loads(json.dumps(self.capture))
        changed["appliedSettings"]["focusDistanceDiopters"] = .2
        self.assertNotEqual(profile["configurationHash"], capture_profile(self.camera, changed)["configurationHash"])
        changed = json.loads(json.dumps(self.capture))
        changed["appliedSettings"]["sessionType"] = "constrained-high-speed"
        self.assertNotEqual(profile["configurationHash"], capture_profile(self.camera, changed)["configurationHash"])

    def test_interrupt_waits_for_native_cleanup_and_retains_capture_list(self):
        controller = Mock()
        completed = {"sourceName":"first.jpg"}
        controller.evaluate.side_effect = [
            {"status":"running", "captures":[completed]},
            {"accepted":True},
            {"status":"canceled", "captures":[completed]},
        ]
        with patch("tools.capture_calibration.time.sleep", side_effect=KeyboardInterrupt):
            result = wait_for_capture(controller, "cancel-test")
        self.assertEqual(result["status"], "canceled")
        self.assertEqual(result["captures"], [completed])
        self.assertIn("cancelCalibrationCapture", controller.evaluate.call_args_list[1].args[0])

    def test_deadline_requests_cancel_then_waits_for_terminal_state(self):
        controller = Mock()
        controller.evaluate.side_effect = [
            {"status":"running", "captures":[]}, {"accepted":True},
            {"status":"canceled", "captures":[{"sourceName":"last.jpg"}]},
        ]
        with patch("tools.capture_calibration.time.monotonic", side_effect=[0, 2]), patch("tools.capture_calibration.time.sleep"):
            result = wait_for_capture(controller, "deadline-test", timeout_s=1)
        self.assertEqual(result["status"], "canceled")
        self.assertEqual(len(result["captures"]), 1)

    def test_unknown_operation_fails_instead_of_polling_forever(self):
        controller = Mock()
        controller.evaluate.return_value = {"status":"unknown"}
        with self.assertRaisesRegex(RuntimeError, "disappeared"):
            wait_for_capture(controller, "missing")

    def test_sift_tolerates_small_offsets_and_detects_obvious_movement(self):
        import cv2
        import numpy as np
        rng = np.random.default_rng(42)
        image = np.zeros((360,640), np.uint8)
        for _ in range(250):
            x,y = rng.integers([10,10],[630,350])
            cv2.circle(image, (int(x),int(y)), int(rng.integers(2,8)), int(rng.integers(50,255)), -1)
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            cv2.imwrite(str(directory / "reference.jpg"), image)
            captures = [{"captureId":"reference", "localFile":"reference.jpg"}, {"captureId":"shifted", "localFile":"shifted.jpg"}]
            for shift, expected in [(.2,"pass"), (12,"retry-required")]:
                moved = cv2.warpAffine(image, np.float32([[1,0,shift],[0,1,0]]), (640,360))
                cv2.imwrite(str(directory / "shifted.jpg"), moved)
                self.assertEqual(sift_sanity(captures, directory)["status"], expected)
            cv2.imwrite(str(directory / "shifted.jpg"), np.zeros_like(image))
            self.assertEqual(sift_sanity(captures, directory)["status"], "unavailable")

    def test_bracket_requires_successful_matched_low_iso_probe(self):
        valid = {"operation":{"status":"complete", "captures":[{
            "matchedTimestamp":True, "controlsApplied":True,
            "appliedExposureTimeNs":100_000_000, "appliedIso":100}]}}
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary)/"probe.json"
            path.write_text(json.dumps(valid))
            self.assertEqual(valid_probe(path)["appliedIso"], 100)
            valid["operation"]["captures"][0]["matchedTimestamp"] = False
            path.write_text(json.dumps(valid))
            with self.assertRaises(ValueError): valid_probe(path)


if __name__ == "__main__":
    unittest.main()
