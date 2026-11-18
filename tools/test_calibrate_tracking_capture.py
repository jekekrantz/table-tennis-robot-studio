import unittest
import numpy as np
from tools.calibrate_tracking_capture import fit_transfer,stripe_mask


class TransferTest(unittest.TestCase):
    def test_held_out_points_do_not_enter_restricted_fit(self):
        rng=np.random.default_rng(4);source=rng.uniform([0,0],[1280,720],(160,2));train=np.arange(160)%3!=0
        target=source*[1.11,1.10]+[-70,-39];target[~train]+=[40,40]
        target[1:8]+=200 # a few training outliers
        matrix,errors,_=fit_transfer(source,target,train)
        np.testing.assert_allclose(matrix,[[1.11,0,-70],[0,1.10,-39],[0,0,1]],atol=1e-4)
        self.assertGreater(np.median(errors[~train]),50)

    def test_rotation_rejects_moved_or_misoriented_camera(self):
        rng=np.random.default_rng(5);a=rng.uniform(0,700,(120,2));r=np.deg2rad(2)
        b=a@np.array([[np.cos(r),np.sin(r)],[-np.sin(r),np.cos(r)]])
        with self.assertRaisesRegex(ValueError,'rotation'):fit_transfer(a,b,np.ones(120,bool))

    def test_metering_finds_white_stripe_instead_of_offset_dark_fascia(self):
        image=np.full((100,240),20,np.uint8);image[39:44,:]=160
        band={'white':[{'x':0,'y':50},{'x':239,'y':50}]}
        mask,diagnostic=stripe_mask(image,band)
        self.assertGreater(np.count_nonzero(mask),200)
        self.assertEqual(np.median(image[mask>0]),160)
        self.assertLess(diagnostic['medianNormalOffsetPx'],-5)


if __name__=='__main__':unittest.main()
