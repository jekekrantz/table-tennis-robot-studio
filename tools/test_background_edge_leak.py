import unittest
import numpy as np
from tools.investigate_exposure_compositing import predict,blur
from tools.investigate_background_edge_leak import predict as cached_predict


class ExposureCompositingTests(unittest.TestCase):
    def case(self):
        rng=np.random.default_rng(18);shape=(12,14)
        a=rng.random((*shape,8));ball=rng.uniform(80,210,a.shape)
        return dict(background=rng.uniform(30,120,shape),instantAlpha=a,
                    instantBall=ball,slice=(slice(None),slice(None)))

    def test_encoded_identity_and_normalized_time_weights(self):
        c=self.case();a=c['instantAlpha'];b=c['background'];l=c['instantBall']
        expected=b*(1-blur(a.mean(axis=2)))+blur((a*l).mean(axis=2))
        np.testing.assert_allclose(predict(c,1,False),expected,atol=1e-12)
        np.testing.assert_allclose(predict(c,1,False,(0,0)),expected,atol=1e-12)

    def test_no_ball_preserves_background_for_both_filter_orders(self):
        c=self.case();c['instantAlpha'][:]=0
        for gamma in [.7,1,2.2]:
            for order in [False,True]:
                np.testing.assert_allclose(predict(c,gamma,order,(.6,-.3)),c['background'],atol=1e-12)

    def test_per_sample_transfer_differs_from_transfer_of_mean(self):
        c=self.case();c['instantAlpha'][:]=1
        # Equal-time 50/50 radiance mixture has its analytic power mean.
        c['instantBall'][...,:4]=60;c['instantBall'][...,4:]=200
        p=predict(c,2,False)
        expected=16+np.sqrt(((60-16)**2+(200-16)**2)/2)
        self.assertAlmostEqual(p[6,7],expected,places=8)
        self.assertGreater(expected,130)

    def test_texture_diagnostic_preserves_opaque_core_and_empty_background(self):
        c=self.case();b=c['background'];a=np.zeros_like(b);a[3:9,4:10]=1
        cached=dict(background=b,coverage=a,ball=np.full_like(b,160),texture=b-80)
        p=cached_predict(cached,'texture-locked',[1,0,1])
        np.testing.assert_allclose(p[a==0],b[a==0]);np.testing.assert_allclose(p[a==1],160)


if __name__=='__main__':unittest.main()
