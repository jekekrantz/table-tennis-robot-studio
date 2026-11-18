import unittest
import numpy as np
from tools.fit_directional_ambient import evaluate,positivity,positivity_jac

class DirectionalAmbientTests(unittest.TestCase):
    def test_positive_irradiance_every_direction(self):
        rng=np.random.default_rng(10);normal=rng.normal(size=(1000,3));normal/=np.linalg.norm(normal,axis=1)[:,None]
        q=np.array([0,0,1,1,.2,-.3,.7]);self.assertGreater(positivity(q),0)
        self.assertTrue(np.all(q[3]+normal@q[4:7]>=0))
        for j in range(7):
            a=q.copy();b=q.copy();a[j]+=1e-6;b[j]-=1e-6
            self.assertAlmostEqual((positivity(a)-positivity(b))/2e-6,positivity_jac(q)[j],places=6)

    def test_image_analytic_jacobian_and_normal_basis(self):
        t=np.linspace(-.006,.006,49);p={'relativeTimes':t,'projected':np.tile([640.,360.,20.,2.],(len(t),1)),'roi':np.array([620,340,661,381]),'imageShape':np.array([720,1280]),'exposureSeconds':.004,'backgroundY':np.full((41,41),80.)}
        camera={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        c={'patch':p,'camera':camera,'offset':[0,0],'scan':(0,'y'),'mask':np.ones((41,41),bool)};q=np.array([.3,1.8,.9,1,.1,-.1,.5]);pred,basis,jac=evaluate(c,q)
        self.assertTrue(np.all(abs(basis[...,4:7])<=basis[...,:1]+1e-10))
        self.assertTrue(np.all((pred-p['backgroundY']*(1-basis[...,0]))>=-1e-10))
        for j in range(7):
            a=q.copy();b=q.copy();a[j]+=1e-5;b[j]-=1e-5;numerical=(evaluate(c,a)[0]-evaluate(c,b)[0])/2e-5
            np.testing.assert_allclose(jac[:,j],numerical.ravel(),rtol=1e-3,atol=1e-3)

    def test_uniform_comparator_uses_front_fill_and_has_zero_unused_columns(self):
        from unittest.mock import patch
        basis=np.ones((2,2,7));basis[...,1]=.3;basis[...,3]=.5
        q=np.array([0,0,1,1,.5,0,0]);c={'patch':{'backgroundY':np.zeros((2,2))},'offset':[0,0],'camera':{},'scan':(0,'y'),'mask':np.ones((2,2),bool)}
        with patch('tools.fit_directional_ambient.render_ray_bases',return_value=(basis,basis*0,basis*0)):
            pred,_,jac=evaluate(c,q,'uniform')
        np.testing.assert_allclose(pred,165);np.testing.assert_allclose(jac[:,4],30);np.testing.assert_array_equal(jac[:,5:],0)

if __name__=='__main__':unittest.main()
