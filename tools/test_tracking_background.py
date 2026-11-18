import unittest
import numpy as np
from tools.analyze_tracking_background import candidates


class ForegroundTests(unittest.TestCase):
    def test_noise_and_white_ball(self):
        expected=np.full((60,100),80,np.float32)
        image=expected.astype(np.uint8)
        variance=np.full_like(expected,4);valid=np.ones_like(image,bool)
        self.assertEqual(candidates(image,expected,variance,valid,3),[])
        yy,xx=np.indices(image.shape);image[(xx-42)**2+(yy-28)**2<=25]=200
        points=candidates(image,expected,variance,valid,3)
        self.assertEqual(len(points),1)
        self.assertAlmostEqual(points[0].x,42);self.assertAlmostEqual(points[0].y,28)
        valid[:]=False
        self.assertEqual(candidates(image,expected,variance,valid,3),[])


if __name__=='__main__':unittest.main()
