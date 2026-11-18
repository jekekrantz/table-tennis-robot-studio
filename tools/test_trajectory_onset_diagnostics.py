import unittest
import numpy as np
from tools.investigate_trajectory_onset import predict
from tools.alternate_illumination_alignment import render

class OnsetTests(unittest.TestCase):
    def case(self):
        t=np.linspace(-.006,.006,49);shape=(61,61);p={'relativeTimes':t,'projected':np.tile([640.,360.,20.,2.],(len(t),1)),'roi':np.array([610,330,671,391]),'imageShape':np.array([720,1280]),'exposureSeconds':.004,'backgroundY':np.full(shape,80.)};cam={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        return {'patch':p,'camera':cam,'offset':np.zeros(2),'scan':(0.,'y'),'q':np.array([.3,1.8,1.,1.,0.,0.,.1])}
    def test_initial_equals_existing_renderer_and_uniform_background_psf_order(self):
        c=self.case();v=np.array([0,0,1,1,.65,1,0]);a=predict(c,v,'position')[0];b=render(c,c['q'],c['offset'])[0];np.testing.assert_allclose(a,b,atol=1e-4)
        np.testing.assert_allclose(predict(c,v,'psf-order')[0],a,atol=1e-4)
    def test_diagnostics_do_not_mutate_cached_projection_or_exposure(self):
        c=self.case();old=c['patch']['projected'].copy();predict(c,np.array([0,0,.9,1.2,.65,1,0]),'geometry');np.testing.assert_array_equal(old,c['patch']['projected']);self.assertEqual(c['patch']['exposureSeconds'],.004);self.assertEqual(c['camera']['radius'],.02)
if __name__=='__main__':unittest.main()
