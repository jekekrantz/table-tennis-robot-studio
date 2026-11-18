import unittest
from pathlib import Path
import numpy as np
from tools.direct_physical_ball_alignment import contribution,project_positions
from tools.rolling_shutter_model import prediction,render_basis
from tools.fit_physics_ball_trajectory import Projector,ModelBridge


class DirectAlignmentTests(unittest.TestCase):
    def test_residual_domain_matches_full_image_including_occlusion(self):
        y,x=np.indices((40,50));background=(40+x*2).astype(float)
        t=np.linspace(-.006,.006,49);projected=np.array([[25+500*dt,20,12,1] for dt in t])
        b=render_basis(t,projected,(0,0,50,40),(40,50),.004,[0,1,0])
        observed=prediction(background,b,'L2',[80,30,60])+np.sin(x)
        residual=observed-background-contribution(background,b,'L2',[80,30,60])
        np.testing.assert_allclose(residual,observed-prediction(background,b,'L2',[80,30,60]),atol=5e-6)

    def test_a_ball_darker_than_background_is_negative_contribution(self):
        b=np.zeros((3,3,4));b[...,0]=1
        values=contribution(np.full((3,3),180.),b,'L0',[100,0])
        np.testing.assert_array_equal(values,np.full((3,3),-80.))

    def test_vector_projection_matches_reference(self):
        camera={'fx':1000,'fy':990,'cx':640,'cy':360,'pose':{'cameraSide':'right','coordinateVersion':3,'alongM':-.5,'distanceM':1.,'heightAboveTableM':.4,'yawDeg':25,'downDeg':15,'rollDeg':-2}}
        points=np.array([[.5,0,.2],[1.5,.2,.1],[2.,-.4,.3]])
        for symmetry in [False,True]:
            p=Projector({**camera,'tableSymmetry180':symmetry},1)
            expected=np.array([p.project(dict(zip(['x','y','z'],row))) for row in points])
            np.testing.assert_allclose(project_positions(points,p),expected,atol=1e-10)

    def test_compact_bridge_preserves_exact_shared_positions_and_contacts(self):
        bridge=ModelBridge(Path(__file__).resolve().parent.parent)
        try:
            calibration={'gravity':9.80665,'timeStep':.004,'maxFlightTime':2,'table':{'length':2.74,'width':1.525,'netHeight':.15},
                'physics':{'ballDiameterM':.04,'ballMassKg':.0027,'airTemperatureC':20,'airPressureKpa':101.325,'dryAirGasConstant':287.05,'sutherlandMu0':1.716e-5,'sutherlandT0':273.15,'sutherlandS':110.4,'dragScale':1,'magnusScale':1,'wind':{'x':0,'y':0,'z':0}}}
            request={'type':'simulateRobotShot','calibration':calibration,'robotPose':{},'shot':{'speedMps':6,'elevationDeg':15,'spinRps':5},'launchTimeSec':0,'times':[0,.005,.2,.4,.6]}
            full=bridge.request(request);compact=bridge.request({**request,'output':'positions'})
            expected=[[s['position'][key] for key in ['x','y','z']] if s else None for s in full['samples']]
            self.assertEqual(compact['positions'],expected);self.assertEqual(compact['bounces'],full['bounces']);self.assertGreater(len(full['bounces']),0)
        finally:
            bridge.close()
            for stream in [bridge.process.stdin,bridge.process.stdout,bridge.process.stderr]:stream.close()


if __name__=='__main__':unittest.main()
