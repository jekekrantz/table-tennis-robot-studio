import tempfile,unittest
from pathlib import Path
import numpy as np
from tools.temporal_background import fit,LinearBackground


class BackgroundTest(unittest.TestCase):
    def test_gradual_light_and_transient_object(self):
        rng=np.random.default_rng(4);t=np.linspace(0,4,31);frames=50+3*t[:,None,None]+rng.normal(0,.6,(31,24,32));frames[8:10,5:15,8:20]+=150
        model=fit(frames,t,tile_rows=7);expected,variance,valid=model.predict(2)
        self.assertLess(np.percentile(abs(expected-56),95),.8)
        self.assertTrue(valid.all());self.assertTrue((variance>=4).all())
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'model.npz';model.save(path);loaded=LinearBackground.load(path)
            np.testing.assert_allclose(loaded.predict(2)[0],expected)

    def test_occluded_pixels_are_invalid(self):
        frames=np.full((8,8,8),50);mask=np.zeros_like(frames,bool);mask[:,:,0]=True
        with np.errstate(all='ignore'):
            model=fit(frames,np.arange(8),mask)
        self.assertFalse(model.predict(3)[2][:,0].any())


if __name__=='__main__':unittest.main()
