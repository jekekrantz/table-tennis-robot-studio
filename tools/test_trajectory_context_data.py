import unittest
import numpy as np
from tools.build_trajectory_context_viewer import image_exposure_center,unproject
from tools.fit_physics_ball_trajectory import Projector


class ContextDataTests(unittest.TestCase):
    def test_display_center_uses_row_exposure_midpoint(self):
        t=np.linspace(-.006,.006,100);p=np.column_stack([40+2000*t,np.full_like(t,20),np.full_like(t,12),np.ones_like(t)])
        center,mid=image_exposure_center(t,p,np.array([3.,2.]),.0034,'y',[80,80])
        expected_mid=.0034*((22+.5)/80-.5)
        np.testing.assert_allclose(center,[43+2000*expected_mid,22],atol=1e-9);self.assertAlmostEqual(mid,expected_mid)

    def test_scan_along_x_has_correct_implicit_center(self):
        t=np.linspace(-.006,.006,100);velocity=1800;skew=.0034
        p=np.column_stack([40+velocity*t,np.full_like(t,40),np.full_like(t,12),np.ones_like(t)])
        center,_=image_exposure_center(t,p,np.array([4.,0.]),skew,'x',[80,80])
        expected=(44+velocity*skew*(.5/80-.5))/(1-velocity*skew/80)
        self.assertAlmostEqual(center[0],expected,places=7)

    def test_world_context_roundtrip_is_source_fit_not_corrected_reference(self):
        c={'fx':1000,'fy':990,'cx':640,'cy':360,'pose':{'cameraSide':'right','coordinateVersion':3,'alongM':-.5,'distanceM':1.,'heightAboveTableM':.4,'yawDeg':25,'downDeg':15,'rollDeg':-2}}
        world=np.array([1.5,.2,.1])
        for symmetry in [False,True]:
            p=Projector({**c,'tableSymmetry180':symmetry},1);point=p.project(dict(zip(['x','y','z'],world)))
            np.testing.assert_allclose(unproject(point,p),world,atol=1e-12)


if __name__=='__main__':unittest.main()
