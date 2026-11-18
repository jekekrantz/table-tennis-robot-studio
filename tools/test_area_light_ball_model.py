import unittest
import numpy as np
from tools.area_light_ball_model import compose,to_linear_y,from_linear_y,render_ray_bases


class AreaLightTests(unittest.TestCase):
    def test_fully_opaque_ball_never_transmits_background(self):
        basis=np.ones((4,5,1))
        for transfer in ['encoded','linear709']:
            a=compose(np.full((4,5),20.),basis,[120],transfer)
            b=compose(np.full((4,5),210.),basis,[120],transfer)
            np.testing.assert_array_equal(a,b)

    def test_partial_coverage_is_brighter_in_linear_light(self):
        basis=np.full((1,1,1),.5)
        encoded=compose(np.array([[16.]]),basis,[235],'encoded')[0,0]
        linear=compose(np.array([[16.]]),basis,[255],'linear709')[0,0]
        self.assertEqual(encoded,125.5);self.assertGreater(linear,encoded+35)

    def test_transfer_roundtrip_nominal_709_constants(self):
        y=np.linspace(0,255,1000)
        np.testing.assert_allclose(from_linear_y(to_linear_y(y)),y,atol=.06)

    def test_ray_sphere_accounts_for_off_axis_silhouette(self):
        t=np.linspace(-.006,.006,49);camera={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),
            'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        areas=[]
        for x in [640.,1200.]:
            p={'relativeTimes':t,'projected':np.tile([x,360.,20.,2.],(len(t),1)),
               'roi':np.array([int(x)-30,330,int(x)+31,391]),'imageShape':np.array([720,1280]),'exposureSeconds':.004}
            b=render_ray_bases(p,[0,0],camera,[0,2],0,'y',samples=8)
            self.assertTrue(np.isfinite(b).all());self.assertGreaterEqual(b[...,0].min(),0);self.assertLessEqual(b[...,0].max(),1)
            areas.append(b[...,0].sum())
        self.assertGreater(areas[1]/areas[0],1.12)


if __name__=='__main__':unittest.main()
