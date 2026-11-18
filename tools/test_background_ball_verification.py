import unittest
import tempfile
from pathlib import Path
import numpy as np
from tools.robust_background import Background,fit,select_frequencies
from tools.ball_image_model import render,moments,foreground_component,expected
from tools.evaluate_ball_background import evaluate


class VerificationTests(unittest.TestCase):
    def test_harmonic_background_rejects_transient_and_predicts_held_out(self):
        rng=np.random.default_rng(8);times=np.sort(rng.uniform(0,8,100))
        frames=60+2*times[:,None,None]+6*np.sin(2*np.pi*3.7*times[:,None,None])+rng.normal(0,.3,(100,12,16))
        frames[20:23,2:8,3:9]+=120
        model=fit(frames,times,[3.7],iterations=9)
        t=3.141;expected=60+2*t+6*np.sin(2*np.pi*3.7*t)
        prediction,_,valid=model.predict(t)
        self.assertTrue(valid.all());self.assertLess(np.percentile(abs(prediction-expected),95),.5)

    def test_motion_blur_preserves_area_and_adds_expected_variance(self):
        roi=(0,0,64,64)
        sharp,_=render([[32,32,12]],roi)
        positions=[[x,32,12] for x in np.linspace(26,38,128)]
        blurred,_=render(positions,roi)
        self.assertLess(abs(sharp.sum()-np.pi*6**2)/(np.pi*6**2),.03)
        self.assertLess(abs(blurred.sum()-sharp.sum())/sharp.sum(),.02)
        a=moments(sharp,[1,0]);b=moments(blurred,[1,0])
        self.assertAlmostEqual(b['center'][0],32,places=5)
        self.assertLess(abs((b['alongVariancePx2']-a['alongVariancePx2'])-12**2/12),.5)
        direction=np.array([12.,0.]);moments(blurred,direction)
        np.testing.assert_array_equal(direction,[12.,0.])

    def test_periodic_term_requires_validation_improvement(self):
        rng=np.random.default_rng(22);times=np.sort(rng.choice(2400,160,replace=False)/240.)
        frames=70+5*np.sin(2*np.pi*99.96*times[:,None,None])+rng.normal(0,.2,(160,12,16))
        frequencies,report=select_frequencies(frames[:128],times[:128],frames[128:],times[128:],240)
        self.assertTrue(any(abs(f-99.96)<.02 for f in frequencies))
        self.assertLess(report['selectedSelectionTrimmedMaeY'],report['linearSelectionTrimmedMaeY']*.25)

    def test_signed_foreground_handles_a_darker_ball(self):
        bg=np.full((30,30),180.);image=bg.copy();yy,xx=np.indices(image.shape);image[(xx-15)**2+(yy-15)**2<25]=70
        component=foreground_component(image,bg,np.ones_like(bg),[15,15])
        self.assertIsNotNone(component);np.testing.assert_allclose(component[2],[15,15])
        self.assertIsNone(foreground_component(bg,bg,np.ones_like(bg),[15,15]))

    def test_blur_comparison_uses_identical_pixels_and_frozen_geometry(self):
        bg=np.full((64,64),40.);radiance={'blur':np.array([100.,80.]),'instant':np.array([100.,80.])}
        projected=np.array([[x,32,12] for x in np.linspace(24,40,64)])
        blurred=render(projected,(0,0,64,64));instant=render([[32,32,12]],(0,0,64,64))
        record={'image':expected(bg,*blurred,radiance['blur']),'background':bg,'variance':np.ones_like(bg),
                'roi':(0,0,64,64),'center':np.array([32.,32.]),'projected':projected,'blur':blurred,'instant':instant}
        metrics,_=evaluate(record,radiance)
        self.assertLess(metrics['blurRmseY'],1e-6)
        self.assertGreater(metrics['instantRmseY'],5)
        self.assertEqual(metrics['blurBackgroundRmseY'],metrics['instantBackgroundRmseY'])
        self.assertAlmostEqual(metrics['predictedEndpointTravelPx'],16)

    def test_saved_background_roundtrip_preserves_prediction_and_crop(self):
        times=np.arange(16,dtype=float)
        frames=np.broadcast_to((50+times)[:,None,None],(16,8,10)).copy()
        model=fit(frames,times)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'background.npz';model.save(path);loaded=Background.load(path)
            for original,recovered in zip(model.predict(4.5,(2,1,7,6)),loaded.predict(4.5,(2,1,7,6))):
                np.testing.assert_array_equal(original,recovered)


if __name__=='__main__':unittest.main()
