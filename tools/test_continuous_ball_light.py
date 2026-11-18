import unittest
from unittest.mock import patch
import numpy as np
from tools.fit_continuous_ball_light import fit


class ContinuousLightTests(unittest.TestCase):
    def test_shared_fit_concatenates_frames_and_recovers_parameters(self):
        rng=np.random.default_rng(16);truth=np.array([.3,-.2,1.4,.4,85,60,25]);cases=[]
        for _ in range(2):
            design=rng.normal(size=(4,5,7));cases.append({'design':design,'patch':{'observedY':design@truth},'mask':np.ones((4,5),bool)})
        def renderer(case,parameters,light_samples):return case['design']@parameters,None
        with patch('tools.fit_continuous_ball_light.render',side_effect=renderer):
            result,history,_=fit(cases,truth+np.array([.1,.1,.1,.1,5,5,5]),np.array([-2,-2,.35,.03,0,0,0]),np.array([2,2,4,1.2,255,255,255]))
        np.testing.assert_allclose(result.x,truth,atol=1e-5);self.assertTrue(result.success);self.assertGreater(len(history),1)

    def test_custom_disk_retains_default_basis(self):
        from tools.area_light_ball_model import render_ray_bases,DISKS
        t=np.linspace(-.006,.006,49);p={'relativeTimes':t,'projected':np.tile([640.,360.,20.,2.],(len(t),1)),'roi':np.array([620,340,661,381]),'imageShape':np.array([720,1280]),'exposureSeconds':.004}
        camera={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        old=render_ray_bases(p,[0,0],camera,[0,2],0,'y',samples=8)
        custom=render_ray_bases(p,[0,0],camera,[0,2],0,'y',samples=8,disk_hypotheses=[DISKS[1]])
        np.testing.assert_array_equal(old[...,[0,1,2,4]],custom)

class AnalyticLightTests(unittest.TestCase):
    def test_xy_gradients_match_central_differences(self):
        from tools.area_light_ball_model import render_ray_bases
        t=np.linspace(-.006,.006,49);p={'relativeTimes':t,'projected':np.tile([640.,360.,20.,2.],(len(t),1)),'roi':np.array([620,340,661,381]),'imageShape':np.array([720,1280]),'exposureSeconds':.004}
        camera={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        def render(xy,grad=False):return render_ray_bases(p,[0,0],camera,xy,0,'y',samples=8,disk_hypotheses=[(1.52,.185)],light_samples=48,light_xy_gradients=grad)
        xy=np.array([.3,1.8]);basis,gx,gy=render(xy,True)
        np.testing.assert_allclose(basis,render(xy),atol=2e-7)
        for j,analytic in enumerate([gx,gy]):
            a=xy.copy();b=xy.copy();a[j]+=1e-5;b[j]-=1e-5;numerical=(render(a,True)[0]-render(b,True)[0])/2e-5
            np.testing.assert_allclose(analytic[...,3],numerical[...,3],atol=1e-4,rtol=.01)

if __name__=='__main__':unittest.main()
