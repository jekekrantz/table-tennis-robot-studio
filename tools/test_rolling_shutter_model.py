import unittest
import numpy as np
from tools.rolling_shutter_model import render_basis,prediction
from tools.ball_image_model import render
from tools.evaluate_ball_rendering_models import optimize_center


class RollingRendererTests(unittest.TestCase):
    def fixture(self,vx=0,vy=0):
        t=np.linspace(-.006,.006,385)
        return t,np.stack([40+vx*t,40+vy*t,np.full_like(t,14),np.ones_like(t)],axis=-1)

    def test_zero_skew_matches_old_renderer(self):
        t,p=self.fixture(1300,-700);q=.004*((np.arange(64)+.5)/64-.5)
        projected=np.stack([np.interp(q,t,p[:,j]) for j in range(4)],axis=-1)
        alpha,shade=render(projected,(0,0,80,80));new=render_basis(t,p,(0,0,80,80),(80,80),.004,[0,1,0],samples=64)
        np.testing.assert_allclose(new[...,0],alpha,atol=1e-6);np.testing.assert_allclose(new[...,1],shade,atol=1e-6)

    def test_static_ball_invariant_under_scan(self):
        t,p=self.fixture();reference=render_basis(t,p,(0,0,80,80),(80,80),.004,[0,1,0])
        for axis in ['x','y']:
            for skew in [-.0034,.0034]:np.testing.assert_allclose(render_basis(t,p,(0,0,80,80),(80,80),.004,[0,1,0],skew,axis),reference,atol=1e-6)

    def test_direction_reversal_changes_slant(self):
        t,p=self.fixture(5000,0)
        def slope(skew):
            b=render_basis(t,p,(0,0,80,80),(80,80),.001,[0,1,0],skew)[...,0]
            y,x=np.indices(b.shape);return float(np.sum(b*(x-40)*(y-40))/b.sum())
        self.assertGreater(slope(.0034),0);self.assertLess(slope(-.0034),0)

    def test_overhead_lights_upper_hemisphere(self):
        t,p=self.fixture();b=render_basis(t,p,(0,0,80,80),(80,80),.004,[0,1,0],psf=0)
        self.assertGreater(b[36,40,2],b[44,40,2]);self.assertAlmostEqual(float(b[40,40,2]),0,places=5)
        ambient=prediction(np.ones((80,80))*40,b,'L1',[100,0]);expected=np.ones((80,80))*40*(1-b[...,0])+100*b[...,0]
        np.testing.assert_allclose(ambient,expected,atol=1e-5)

    def test_offset_is_applied_before_row_timing(self):
        t,p=self.fixture(4000,0);b=render_basis(t,p,(0,0,80,80),(80,80),.001,[0,1,0],.0034,offset=(0,8))
        y,x=np.indices(b.shape[:2]);cx=float((x*b[...,0]).sum()/b[...,0].sum())
        self.assertGreater(cx,40.8)

    def test_position_fit_recovers_shift_and_keeps_background_fixed(self):
        t,projected=self.fixture(2000,300);background=np.full((80,80),40.,np.float32)
        basis=render_basis(t,projected,(0,0,80,80),(80,80),.004,[0,1,0],offset=(5,-3))
        image=prediction(background,basis,'L0',[100,80]).astype(np.float32)
        p={'relativeTimes':t,'projected':projected,'roi':np.array([0,0,80,80]),'imageShape':np.array([80,80]),
           'exposureSeconds':.004,'normalZ':np.array([0,1,0]),'searchMask':np.ones((80,80),bool),'backgroundY':background,'observedY':image}
        _,_,result=optimize_center(p,'R0','L0',[100,80])
        np.testing.assert_allclose(result['offsetPx'],[5,-3],atol=.1)
        self.assertLess(result['correctedSumAbsY'],result['rawSumAbsY']*.01)
        np.testing.assert_array_equal(p['backgroundY'],background)

    def test_exposure_integrates_both_sides_of_contact(self):
        t,p=self.fixture();p[:,0]=40+1000*abs(t)
        basis=render_basis(t,p,(0,0,80,80),(80,80),.004,[0,1,0],samples=64)
        y,x=np.indices((80,80));center=float(np.sum(x*basis[...,0])/basis[...,0].sum())
        self.assertAlmostEqual(center,41,delta=.1)


if __name__=='__main__':unittest.main()
