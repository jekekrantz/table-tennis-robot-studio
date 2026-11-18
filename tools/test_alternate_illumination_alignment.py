import tempfile,unittest
from pathlib import Path
import numpy as np
from tools.alternate_illumination_alignment import render,align_job,acceptable,pyramid,costs,safe_footprint

class AlternatingTests(unittest.TestCase):
    def test_acceptance_requires_both_objectives_and_safe_support(self):
        a={'sumAbsY':10.,'robustSumY':11.}
        self.assertTrue(acceptable(a,{'sumAbsY':9.,'robustSumY':10.},True))
        self.assertFalse(acceptable(a,{'sumAbsY':9.,'robustSumY':12.},True))
        self.assertFalse(acceptable(a,{'sumAbsY':9.,'robustSumY':10.},False))

    def test_pyramid_support_excludes_partial_mask_blocks(self):
        mask=np.ones((40,40),bool);mask[10,10]=False
        image,small=pyramid(np.zeros((40,40)),mask,.5);self.assertEqual(image.shape,(20,20));self.assertFalse(small[5,5]);self.assertEqual(small.sum(),399)

    def test_direct_alignment_recovers_synthetic_shift_and_retains_anchor(self):
        t=np.linspace(-.006,.006,49);yy,xx=np.indices((51,51));shape=(51,51)
        p={'relativeTimes':t,'projected':np.tile([640.,360.,20.,2.],(len(t),1)),'roi':np.array([615,335,666,386]),'imageShape':np.array([720,1280]),'exposureSeconds':.004,'backgroundY':60+10*np.sin(xx*.4)*np.cos(yy*.3),'annulus':np.zeros(shape,bool),'valid':np.ones(shape,bool),'searchMask':np.ones(shape,bool)}
        camera={'fx':1000.,'fy':1000.,'cx':640.,'cy':360.,'position':np.zeros(3),'right':np.array([1.,0,0]),'up':np.array([0.,0,1]),'forward':np.array([0.,1,0]),'radius':.02}
        c={'frame':1,'split':'train','patch':p,'camera':camera,'scan':(0,'y'),'mask':np.ones(shape,bool),'offset':[0.,0.],'anchor':[0.,0.]};q=np.array([.3,1.8,1.,1.,0.,0.,.1]);truth=np.array([1.1,-.6]);p['observedY']=render(c,q,truth)[0]
        with tempfile.TemporaryDirectory() as tmp:
            r=align_job((c,q,Path(tmp)))
            np.testing.assert_allclose(r['offsetPx'],truth,atol=.04);self.assertLess(r['after']['sumAbsY'],r['before']['sumAbsY']);self.assertTrue(np.max(abs(np.array(r['offsetPx'])-r['anchorPx']))<=3)
            for level in ['half','full']:self.assertTrue((Path(tmp)/'frame-000001'/level/'patches.npz').exists())
        p['annulus'][25,25]=True;basis=np.zeros((51,51,4));basis[25,25,0]=1;self.assertFalse(safe_footprint(basis,c))

if __name__=='__main__':unittest.main()
