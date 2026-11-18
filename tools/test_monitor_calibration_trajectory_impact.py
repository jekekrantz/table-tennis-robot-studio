import unittest
import numpy as np
from tools.fit_physics_ball_trajectory import Projector
from tools.analyze_monitor_calibration_trajectory_impact import project,inverse_at_height,pose_fit


class CalibrationSensitivityTests(unittest.TestCase):
    def setUp(self):
        self.camera=dict(fx=1035,fy=1034,cx=640.46,cy=359.48,pose=dict(alongM=-.55,distanceM=.92,heightAboveTableM=.35,yawDeg=26.7,downDeg=15.3,rollDeg=-1.7,cameraSide='right',coordinateVersion=3))
        self.p=Projector(self.camera,1);self.K=np.array([[1035,0,640.46],[0,1034,359.48],[0,0,1.]])
        self.R=np.stack([self.p.right,-self.p.up,self.p.forward]);self.C=self.p.position
        self.points=np.array([[x,y,z] for x in [.3,1.,2.] for y in [-.5,.1,.6] for z in [0,.15,.3]])

    def test_cv_projection_matches_existing_coordinate_system(self):
        expected=np.array([self.p.project(dict(zip(['x','y','z'],p)))[:2] for p in self.points])
        np.testing.assert_allclose(project(self.points,self.K,np.zeros(5),self.R,self.C),expected,atol=1e-10)

    def test_distorted_rays_intersect_original_height(self):
        D=np.array([.115,-.173,-.00007,.00116,0])
        pixels=project(self.points,self.K,D,self.R,self.C)
        # Calibration applies inside the recorded viewport; high-order radial
        # polynomials need not be invertible at arbitrary far off-screen rays.
        inside=(pixels[:,0]>=0)&(pixels[:,0]<1280)&(pixels[:,1]>=0)&(pixels[:,1]<720)
        self.assertGreater(inside.sum(),5)
        recovered=inverse_at_height(pixels[inside],self.points[inside,2],self.K,D,self.R,self.C)
        np.testing.assert_allclose(recovered,self.points[inside],atol=2e-6)

    def test_identical_intrinsics_do_not_change_pose(self):
        table=self.points[self.points[:,2]==0];pixels=project(table,self.K,np.zeros(5),self.R,self.C)
        R,C,rms=pose_fit(table,pixels,self.K,np.zeros(5),self.R,self.C)
        np.testing.assert_allclose(R,self.R,atol=1e-10);np.testing.assert_allclose(C,self.C,atol=1e-10);self.assertLess(rms,1e-9)

    def test_projector_applies_measured_distortion_and_curves_table_lines(self):
        D=np.array([.115,-.173,-.00007,.00116,0])
        camera={**self.camera,'distortion':D.tolist()};p=Projector(camera,1)
        expected=project(self.points,self.K,D,self.R,self.C)
        actual=np.array([p.project(dict(zip('xyz',point)))[:2] for point in self.points])
        np.testing.assert_allclose(actual,expected,atol=1e-9)
        lines=p.table_polylines({'length':2.74,'width':1.525,'netHeight':.15})
        self.assertEqual(len(lines),13)
        near=np.array(lines[0][1]);line=np.cross([*near[0,:2],1],[*near[-1,:2],1]);line/=np.linalg.norm(line[:2])
        self.assertGreater(np.max(abs(np.c_[near[:,:2],np.ones(len(near))]@line)),.05)


if __name__=='__main__':unittest.main()
