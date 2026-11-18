import unittest
import numpy as np
from tools.ball_material_model import MaterialProbe,rough_geometry,rough_coefficients,predict_material,jacobian_material

class MaterialTests(unittest.TestCase):
    def test_zero_roughness_and_highlight_preserve_lambert_exactly(self):
        base=np.arange(10,dtype=float);np.testing.assert_array_equal(predict_material(base,base*2,base*3,base,[0,0]),base)
        self.assertEqual(rough_coefficients(0),(1.,0.))

    def test_material_analytic_jacobian(self):
        rng=np.random.default_rng(3);a,b,c=rng.random((3,10));p=np.array([.3,7.]);j=jacobian_material(a,b,c,p)
        for k in range(2):
            x=p.copy();y=p.copy();x[k]+=1e-6;y[k]-=1e-6
            np.testing.assert_allclose(j[:,k],(predict_material(a,a,b,c,x)-predict_material(a,a,b,c,y))/2e-6,atol=1e-8)

    def test_grazing_directions_are_finite(self):
        x=np.array([0.,1e-10,.5,1]);r=rough_geometry(x,x,np.array([0.,0.,1.,1.]));self.assertTrue(np.isfinite(r).all());self.assertTrue((r>=0).all())

    def test_rejects_nonphysical_first_order_environment(self):
        with self.assertRaises(ValueError):MaterialProbe(1,[0,0,1])

    def test_probe_appends_without_changing_existing_basis(self):
        from tools.area_light_ball_model import render_ray_bases
        t=np.linspace(-.006,.006,9);p={'relativeTimes':t,'projected':np.tile([640.,360.,20.,2.],(len(t),1)),'roi':np.array([620,340,661,381]),'imageShape':np.array([720,1280]),'exposureSeconds':.004}
        camera={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        kw=dict(samples=8,disk_hypotheses=[(1.52,.185)],light_samples=12,ambient_normals=True)
        base=render_ray_bases(p,[0,0],camera,[.3,2],0,'y',**kw)
        out=render_ray_bases(p,[0,0],camera,[.3,2],0,'y',material=MaterialProbe(100,[0,0,20],24),**kw)
        np.testing.assert_array_equal(out[...,:7],base);self.assertTrue(np.isfinite(out).all());self.assertTrue((out[...,7:]>=0).all())

if __name__=='__main__':unittest.main()
