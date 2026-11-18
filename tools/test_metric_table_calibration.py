import unittest
import numpy as np
from tools.metric_table_calibration import Score, initialize
from tools.test_generalized_hough_table import fixture


class MetricCalibrationTest(unittest.TestCase):
    def test_metric_assignments_recover_rendered_scale(self):
        image,k,up,r,t=fixture()
        result=initialize(image,k,up)
        center=-r.T@t
        self.assertTrue(result['candidates'])
        error=min(np.linalg.norm(np.abs(c['cameraCenterM'])-np.abs(center)) for c in result['candidates'])
        self.assertLess(error,.2)
        for candidate in result['candidates']:
            for stage in candidate['stages']:
                self.assertGreaterEqual(stage['after']+1e-10,stage['before'])

    def test_blank_abstains(self):
        image,k,up,_,_=fixture()
        result=initialize(np.full_like(image,80),k,up)
        self.assertFalse(result['candidates'])
        self.assertFalse(result['accepted'])

    def test_input_gravity_is_not_mutated(self):
        image,k,up,_,_=fixture();up=up*9.8;saved=up.copy()
        initialize(np.full_like(image,80),k,up)
        np.testing.assert_array_equal(up,saved)


if __name__=='__main__':unittest.main()
