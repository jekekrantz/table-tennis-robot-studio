import unittest
import numpy as np
from tools.diagnose_cached_ball_blur import blur_signal

class BlurTests(unittest.TestCase):
    def test_zero_blur_is_exact_and_does_not_mutate(self):
        a=np.arange(100,dtype=float).reshape(10,10);b=blur_signal(a,0);np.testing.assert_array_equal(a,b);b[0,0]=200;self.assertEqual(a[0,0],0)
    def test_signal_flux_preserved_away_from_crop_boundary(self):
        a=np.zeros((51,51));a[25,25]=100;b=blur_signal(a,1.2);self.assertAlmostEqual(float(b.sum()),100,places=6);self.assertLess(b[25,25],100);np.testing.assert_array_equal(blur_signal(a*0,1.2),a*0)

if __name__=='__main__':unittest.main()
