import unittest

from tools.evaluate_monitor_psf_sampling import _invert_curve


def curve(measured):
    return [
        {"rendererSigmaPx": sigma, "measuredSigmaPx": value,
         "status": "estimated"}
        for sigma, value in zip((0.0, 0.3, 0.6, 0.9, 1.2), measured)
    ]


class MonitorPsfSamplingTests(unittest.TestCase):
    def test_small_quantization_reversal_isotonic_corrected_and_inverted(self):
        result = _invert_curve(
            curve((0.535, 0.514, 0.709, 0.962, 1.246)), 0.82)

        self.assertEqual(result["status"], "estimated")
        self.assertAlmostEqual(result["isotonicCorrectionMaxPx"], 0.0105)
        self.assertAlmostEqual(result["isotonicMeasuredSigmaCurvePx"][0], 0.5245)
        self.assertAlmostEqual(result["rendererEquivalentSigmaPx"], 0.6 +
                               (0.82 - 0.709) / (0.962 - 0.709) * 0.3)
        self.assertFalse(result["outsideCalibratedRange"])

    def test_large_nonmonotonicity_is_rejected(self):
        result = _invert_curve(
            curve((0.60, 0.48, 0.70, 0.95, 1.25)), 0.82)

        self.assertEqual(result["status"], "unavailable")
        self.assertGreater(result["isotonicCorrectionMaxPx"], 0.05)

    def test_out_of_range_estimate_is_flagged_and_clamped(self):
        result = _invert_curve(
            curve((0.53, 0.56, 0.71, 0.96, 1.24)), 1.30)

        self.assertEqual(result["status"], "estimated")
        self.assertTrue(result["outsideCalibratedRange"])
        self.assertAlmostEqual(result["rendererEquivalentSigmaPx"], 1.2)

    def test_insufficient_curve_spread_is_rejected(self):
        result = _invert_curve(
            curve((0.50, 0.55, 0.60, 0.65, 0.70)), 0.60)

        self.assertEqual(result["status"], "unavailable")
        self.assertIn("insufficient measured spread", result["reason"])


if __name__ == "__main__":
    unittest.main()
