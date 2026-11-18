import unittest
import numpy as np
from tools.fit_deformable_ball_alignment import shape_matrix
from tools.area_light_ball_model import render_ray_bases

class DeformationTests(unittest.TestCase):
    def test_positive_shape_bounds_and_identity(self):
        np.testing.assert_array_equal(shape_matrix([0,0,0]),np.eye(2))
        for s in [-np.log(1.1),np.log(1.1)]:
            for a,b in [(.06,.06),(-.06,.06),(.06,-.06)]:
                m=shape_matrix([s,a,b]);eig=np.linalg.eigvalsh(m);self.assertGreater(eig[0],.83);self.assertLess(eig[-1],1.2);self.assertLess(eig[-1]/eig[0],1.186)

    def test_identity_and_ellipse_coverage(self):
        t=np.linspace(-.006,.006,49);p={'relativeTimes':t,'projected':np.tile([640.,360.,20.,2.],(len(t),1)),'roi':np.array([610,330,671,391]),'imageShape':np.array([720,1280]),'exposureSeconds':.004}
        c={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        def render(m):return render_ray_bases(p,[0,0],c,[0,2],0,'y',samples=4,psf=0,disk_hypotheses=[],image_shape_matrix=m)[...,0]
        base=render(None);np.testing.assert_allclose(base,render(np.eye(2)),atol=1e-6)
        scaled=render(shape_matrix([np.log(1.1),0,0]));self.assertAlmostEqual(float(scaled.sum()/base.sum()),1.21,delta=.03)
        elliptical=render(shape_matrix([0,.06,0]));yy,xx=np.indices(base.shape);self.assertGreater(float((elliptical*(xx-30)**2).sum()),float((elliptical*(yy-30)**2).sum()));self.assertAlmostEqual(float(elliptical.sum()/base.sum()),1.,delta=.03)

class DeformedLightingGradientTests(unittest.TestCase):
    def test_shared_light_gradients_with_nonidentity_shape(self):
        from tools.test_trajectory_onset_diagnostics import OnsetTests
        from tools.fit_directional_ambient import evaluate
        c=OnsetTests().case();c['mask']=np.ones(c['patch']['backgroundY'].shape,bool);c['shapeMatrix']=shape_matrix([.02,.04,-.02]);q=c['q'];pred,b,j=evaluate(c,q)
        for k in [0,1,2,3,4,5,6]:
            a=q.copy();b=q.copy();a[k]+=1e-5;b[k]-=1e-5;numeric=(evaluate(c,a)[0]-evaluate(c,b)[0])/2e-5
            np.testing.assert_allclose(j[:,k],numeric.ravel(),atol=.002,rtol=.002)

if __name__=='__main__':unittest.main()
