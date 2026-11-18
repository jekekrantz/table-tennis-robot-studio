import unittest
import numpy as np
from tools.refine_per_frame_position_reference import refine_patch
from tools.evaluate_ball_rendering_models import basis_at
from tools.direct_physical_ball_alignment import contribution


class PerFrameReferenceTests(unittest.TestCase):
    def fixture(self):
        t=np.linspace(-.006,.006,385);p={'relativeTimes':t,'projected':np.column_stack([40+1400*t,40+200*t,np.full_like(t,12),np.ones_like(t)]),
            'roi':np.array([0,0,80,80]),'imageShape':np.array([80,80]),'exposureSeconds':.004,'normalZ':np.array([0,1,0]),
            'backgroundY':np.full((80,80),40.,np.float32),'varianceY2':np.ones((80,80)), 'valid':np.ones((80,80),bool),'searchMask':np.ones((80,80),bool)}
        return p

    def test_final_direct_pass_recovers_subpixel_reference(self):
        p=self.fixture();truth=np.array([5.25,-3.4]);basis=basis_at(p,'RyReverse',truth,samples=64)
        p['observedMinusBackgroundY']=contribution(p['backgroundY'],basis,'L2',[90,25,70])
        before,after,result=refine_patch(p,'RyReverse','L2',[90,25,70],[4.6,-2.8])
        np.testing.assert_allclose(result['offsetPx'],truth,atol=.02)
        self.assertLess(result['afterSearchSumAbsY'],result['beforeSearchSumAbsY']*.01)
        self.assertTrue(result['validReference']);self.assertTrue(np.all(np.linalg.eigvalsh(result['conditionalCovariancePx2'])>0))

    def test_missing_ball_cannot_be_valid_reference(self):
        p=self.fixture();p['observedMinusBackgroundY']=np.zeros((80,80))
        _,_,result=refine_patch(p,'R0','L2',[90,25,70],[0,0])
        self.assertFalse(result['validReference']);self.assertEqual(result['status'],'poor-ball-evidence')
        self.assertLessEqual(result['afterSearchSumAbsY'],result['beforeSearchSumAbsY'])


if __name__=='__main__':unittest.main()
