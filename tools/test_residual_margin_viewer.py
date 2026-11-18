import unittest
import numpy as np
from scipy.ndimage import distance_transform_edt
from tools.prepare_residual_margin_viewer import score,aggregate

class MarginTests(unittest.TestCase):
 def test_exact_scores_nested_masks_and_matched_noise(self):
  footprint=np.zeros((15,15),bool);footprint[7,7]=True;d=distance_transform_edt(~footprint);valid=np.ones_like(footprint)
  a=score(np.full((15,15),4.),np.full((15,15),2.),np.ones((15,15)),d,valid,0);b=score(np.full((15,15),4.),np.full((15,15),2.),np.ones((15,15)),d,valid,2)
  self.assertEqual(a['pixels'],1);self.assertEqual(b['pixels'],13);self.assertEqual(b['noiseSumAbsY'],13);self.assertEqual(b['after']['sumAbsY'],26);self.assertEqual(b['before']['ratioToNoise'],4);self.assertFalse(b['clipped'])
 def test_boundary_and_invalid_support_flagged(self):
  d=np.zeros((3,3));v=np.ones((3,3),bool);self.assertTrue(score(d,d,d+1,d,v,0)['clipped'])
  f=np.zeros((15,15),bool);f[7,7]=True;d=distance_transform_edt(~f);v=np.ones_like(f);v[7,8]=False;self.assertTrue(score(d,d,np.ones_like(d),d,v,2)['clipped'])
 def test_common_cohort_is_fixed_by_largest_margin(self):
  def rec(clipped):return {'scores':{'0':{'pixels':1,'noiseSumAbsY':1,'clipped':False,'before':{'sumAbsY':4},'after':{'sumAbsY':2}},'24':{'clipped':clipped}}}
  rows=[rec(False),rec(True)];self.assertEqual(aggregate(rows,0)['frames'],2);self.assertEqual(aggregate(rows,0,True)['frames'],1);self.assertEqual(aggregate(rows,0,True)['after']['ratioToNoise'],2)

if __name__=='__main__':unittest.main()
