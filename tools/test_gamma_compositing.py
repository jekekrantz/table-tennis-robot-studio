import unittest
import numpy as np
from tools.evaluate_cached_gamma_compositing import compose

class GammaTests(unittest.TestCase):
 def case(self,a):return {'coverage':np.array([a],float),'background':np.array([40.]),'ball':np.array([200.])}
 def test_identity_gamma_matches_encoded(self):
  for alpha in [0,.1,.5,1]:
   c=self.case(alpha);np.testing.assert_allclose(compose(c,[1,1.1,-5],'power'),compose(c,[1,1.1,-5],'encoded'),atol=1e-10)
 def test_gamma_preserves_opaque_and_empty_endpoints(self):
  for gamma in [.5,1,2.2,3]:
   self.assertAlmostEqual(compose(self.case(0),[gamma,1,0],'power')[0],40.)
   self.assertAlmostEqual(compose(self.case(1),[gamma,1,0],'power')[0],200.)
 def test_linear_light_mixture_brighter_than_encoded(self):
  c=self.case(.5);self.assertGreater(compose(c,[2.2,1,0],'power')[0],compose(c,[1,1,0],'encoded')[0])
  self.assertGreater(compose(c,[1,1,0],'709')[0],compose(c,[1,1,0],'encoded')[0])

if __name__=='__main__':unittest.main()
