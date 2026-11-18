import json,subprocess,unittest
import numpy as np
from tools.fit_physics_ball_trajectory import Projector


class TrackingProjectorTest(unittest.TestCase):
    def test_version3_matches_app_on_both_sides_and_resizes(self):
        for side in ['left','right']:
            pose={'alongM':.3,'distanceM':1.5,'heightAboveTableM':.7,'yawDeg':12,'downDeg':21,'rollDeg':-4,'cameraSide':side,'coordinateVersion':3}
            camera={'fx':930,'fy':931,'cx':639.5,'cy':359.5,'pose':pose}
            for scale in [1,.5]:
                p=Projector(camera,scale)
                program="const c=require('./camera-extrinsic-calibration.js');const p="+json.dumps(pose)+";process.stdout.write(JSON.stringify(c.modelGeometry(p,{fx:930,fy:931,cx:639.5,cy:359.5,referenceWidth:1280,referenceHeight:720,width:"+str(1280*scale)+",height:"+str(720*scale)+"},{length:2.74,width:1.525,netHeight:.15},p.cameraSide).corners));"
                expected=json.loads(subprocess.check_output(['node','-e',program],text=True))
                for world,point in zip([(0,-.7625),(0,.7625),(2.74,.7625),(2.74,-.7625)],expected):
                    actual=p.project({'x':world[0],'y':world[1],'z':0})
                    np.testing.assert_allclose(actual[:2],[point['x'],point['y']],atol=1e-8)


if __name__=='__main__':unittest.main()
