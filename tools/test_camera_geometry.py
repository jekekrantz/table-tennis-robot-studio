import unittest
import subprocess,json
import numpy as np
from tools.camera_geometry import metadata_model,project,unproject,table_origin_pose,gravity_prior,compare_mode_intrinsics

class GeometryTest(unittest.TestCase):
    def model(self):
        return metadata_model({'intrinsicCalibration':[2906.25,2906.25,2000,1500,0],'distortion':[0]*5},
             {'jpegOrientationDeg':0,'cropRegion':[0,0,4000,3000],'width':3840,'height':2160,
              'configurationHash':'test','focusDistanceDiopters':.5})

    def test_centered_aspect_crop_and_projection(self):
        model=self.model()
        self.assertAlmostEqual(model['K'][0][0],2790)
        self.assertAlmostEqual(model['K'][1][2],1079.5)
        points=np.array([[.1,.2,2],[-.4,.1,3]])
        uv,valid=project(points,model)
        np.testing.assert_allclose(unproject(uv,model),points/points[:,2,None],atol=1e-10)
        self.assertTrue(valid.all())
        self.assertFalse(project([[1,0,-1]],model)[1][0])

    def test_gravity_adapter_matches_deployed_frame_convention(self):
        samples = [[9,i,i,i,3,9.6226,.106,1.888] for i in range(6)]
        prior = gravity_prior({'operation':{'captures':[{'captureProfile':{'sensorOrientationDeg':90,'jpegOrientationDeg':0}}]}}, {'samples':samples})
        up=np.array([-.106,-9.6226,-1.888]);up/=np.linalg.norm(up)
        np.testing.assert_allclose(prior['tableUpCamera'],up)
        self.assertEqual(prior['sampleCount'],6)

    def test_gravity_vector_agrees_with_actual_js_projected_vertical(self):
        samples=[[9,i,i,i,3,9.6226,.106,1.888] for i in range(6)]
        sidecar={'operation':{'captures':[{'captureProfile':{'sensorOrientationDeg':90,'jpegOrientationDeg':0}}]}}
        prior=gravity_prior(sidecar,{'samples':samples})
        program="const c=require('./camera-extrinsic-calibration.js');const o="+json.dumps(prior['orientation'])+";const g=c.modelGeometry({alongM:0,distanceM:1,heightAboveTableM:.6,yawDeg:0,downDeg:o.downDeg,rollDeg:o.rollDeg,fovScale:1},{width:640,height:360,horizontalFovDeg:70},{length:2.74,width:1.525,netHeight:.15},'left');const p=g.netPosts[0];process.stdout.write(JSON.stringify([p[0],p[p.length-1]]));"
        points=json.loads(subprocess.check_output(['node','-e',program],text=True))
        focal=320/np.tan(np.deg2rad(35))
        camera=[np.array([(p['x']-320)*p['depth']/focal,(p['y']-180)*p['depth']/focal,p['depth']]) for p in points]
        np.testing.assert_allclose((camera[1]-camera[0])/.15,prior['tableUpCamera'],atol=1e-10)

    def test_table_origin_adapter_preserves_camera_points(self):
        rotation=np.array([[0,-1,0],[0,0,-1],[1,0,0]])
        translation=np.array([.1,.2,3])
        r,t=table_origin_pose(rotation,translation)
        min_origin=np.array([[0,0,0],[2.74,.7625,0]])
        np.testing.assert_allclose(min_origin@r.T+t,(min_origin-[1.37,0,0])@rotation.T+translation)

    def test_inferred_equivalent_sensor_window_recovers_known_mapping(self):
        camera={"intrinsicCalibration":[2906.25,2906.25,2000.,1500.,0.],"distortion":None}
        profile={"cropRegion":[0,0,4000,3000],"recordingSize":{"width":1280,"height":720},
                 "configurationSignature":"synthetic-high-speed","focusDistanceDiopters":2.5}
        scale=1280./3600.
        fitted=np.asarray([[2906.25*scale,0.,(2000.-200.)*scale-.5],
                           [0.,2906.25*scale,(1500.-500.)*scale-.5],[0.,0.,1.]])
        comparison=compare_mode_intrinsics(camera,profile,fitted,"720p240")
        window=comparison["impliedEquivalentSensorWindowPx"]
        np.testing.assert_allclose([window["left"],window["top"],window["width"],window["height"]],
                                   [200.,500.,3600.,2025.],atol=1e-8)
        self.assertIn("not measured sensor crop",comparison["impliedWindowMeaning"])

if __name__ == '__main__':unittest.main()
