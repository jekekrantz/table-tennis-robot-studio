import unittest
import numpy as np
from tools.local_background_inpainting import predict,protected_masks
from tools.ball_image_model import render,expected


class LocalInpaintingTests(unittest.TestCase):
    def fixture(self):
        y,x=np.indices((100,120));base=50+40*(x>60)+5*np.sin(x*.4)
        footprint=(x-60)**2+(y-50)**2<8**2
        return x,y,base.astype(float),footprint

    def test_recovers_offset_and_preserves_texture(self):
        x,y,base,mask=self.fixture();image=base+7
        out=predict(image,base,np.ones_like(base),np.ones_like(mask),mask)
        self.assertEqual(out.selected,'offset')
        self.assertLess(np.max(abs(out.backgrounds[out.selected][out.hole]-image[out.hole])),.02)
        np.testing.assert_allclose(np.diff(out.backgrounds['offset'],axis=1),np.diff(base,axis=1),atol=1e-10)

    def test_recovers_plane_with_contaminated_ring(self):
        x,y,base,mask=self.fixture();rng=np.random.default_rng(2)
        truth=base+4+.14*(x-60)-.1*(y-50);image=truth+rng.normal(0,.3,base.shape)
        hole,ring=protected_masks(mask);locations=np.flatnonzero(ring);image.flat[rng.choice(locations,len(locations)//12,replace=False)]+=70
        out=predict(image,base,np.ones_like(base),np.ones_like(mask),mask)
        self.assertEqual(out.selected,'plane')
        self.assertLess(np.mean(abs(out.backgrounds['plane'][hole]-truth[hole])),.3)

    def test_current_masked_pixels_cannot_change_fit_or_selection(self):
        x,y,base,mask=self.fixture();image=base+5+.1*x;hole,_=protected_masks(mask)
        corrupted=image.copy();corrupted[hole]=np.random.default_rng(6).uniform(-1000,1000,hole.sum())
        a=predict(image,base,np.ones_like(base),np.ones_like(mask),mask)
        b=predict(corrupted,base,np.ones_like(base),np.ones_like(mask),mask)
        self.assertEqual(a.selected,b.selected)
        for key in a.backgrounds:np.testing.assert_array_equal(a.backgrounds[key],b.backgrounds[key])
        self.assertFalse(np.any(a.hole&a.ring))

    def test_insufficient_support_abstains(self):
        x,y,base,mask=self.fixture()
        out=predict(base+8,base,np.ones_like(base),np.zeros_like(mask),mask)
        self.assertEqual(out.selected,'none');np.testing.assert_array_equal(out.backgrounds['none'],base)

    def test_perfect_prediction_not_changed(self):
        x,y,base,mask=self.fixture();out=predict(base,base,np.ones_like(base),np.ones_like(mask),mask)
        self.assertEqual(out.selected,'none')

    def test_invalid_shapes_and_margins_rejected(self):
        with self.assertRaises(ValueError):protected_masks(np.ones((3,3)),ring_px=0)
        with self.assertRaises(ValueError):predict(np.zeros((2,3)),np.zeros((3,2)),np.ones((2,3)),np.ones((2,3)),np.ones((2,3)))

    def test_exposure_blurred_ball_preserved_under_lighting_change(self):
        x,y,base,_=self.fixture();truth=base+5+.08*(x-60)-.06*(y-50)
        projected=[[q,50,12] for q in np.linspace(48,72,64)]
        alpha,shade=render(projected,(0,0,120,100));image=expected(truth,alpha,shade,[100,80])
        out=predict(image,base,np.ones_like(base),np.ones_like(base,bool),alpha>.005)
        self.assertEqual(out.selected,'plane')
        self.assertLess(np.mean(abs(out.backgrounds['plane'][out.hole]-truth[out.hole])),.02)
        signal=image-truth;recovered=image-out.backgrounds['plane']
        self.assertLess(abs(np.sum(abs(recovered[alpha>.01]))/np.sum(abs(signal[alpha>.01]))-1),.001)


if __name__=='__main__':unittest.main()
