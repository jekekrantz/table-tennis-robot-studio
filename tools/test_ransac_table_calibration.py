import unittest
import numpy as np
from tools.ransac_table_calibration import minimal_hypotheses,consensus,initialize
from tools.nearest_stripe_initialization import project,image_line
from tools.generalized_hough_table import plane_basis,pose
from tools.test_generalized_hough_table import fixture


class RansacLinesTest(unittest.TestCase):
    def test_minimal_line_triplet_contains_exact_metric_pose(self):
        image,k,up,r,t=fixture();observed=[]
        for points in ([[-1.35,-.7425,0],[1.35,-.7425,0]],
                       [[-1.35,.7425,0],[1.35,.7425,0]],
                       [[1.35,-.7425,0],[1.35,.7425,0]]):
            uv,_=project(points,r,t,k);plane=k.T@image_line(uv);plane/=np.linalg.norm(plane)
            d=np.cross(up,plane);d/=np.linalg.norm(d)
            observed.append({'plane':plane,'direction':d,'ends':uv,'length':100,'weight':100})
        proposals=minimal_hypotheses(*observed,k,up,image.shape)
        self.assertTrue(proposals)
        expected=-r.T@t;basis=plane_basis(up)
        errors=[]
        for p,_ in proposals:
            rr,tt=pose(p,basis);center=-rr.T@tt
            errors.append(np.linalg.norm(abs(center)-abs(expected)))
        self.assertLess(min(errors),1e-8)

    def test_blank_abstains_without_mutating_gravity(self):
        image,k,up,_,_=fixture();saved=up.copy()
        result=initialize(np.full_like(image,70),k,up,trials=10)
        self.assertFalse(result['candidates']);np.testing.assert_array_equal(up,saved)

    def test_fragments_do_not_multiply_physical_stripe_votes(self):
        image,k,up,r,t=fixture();basis=plane_basis(up)
        yaw=np.arctan2((basis.T@r[:,0])[1],(basis.T@r[:,0])[0]);c=-r.T@t
        p=[yaw,c[2],-c[0],-c[1]]
        uv,_=project([[-1.35,-.7425,0],[1.35,-.7425,0]],r,t,k)
        obs=[{'ends':uv,'length':500,'weight':100}]
        first=consensus(p,basis,k,obs,image.shape)[0]
        repeated=consensus(p,basis,k,obs*20,image.shape)[0]
        self.assertAlmostEqual(first,repeated)

    def test_invalid_gravity_rejected(self):
        image,k,_,_,_=fixture()
        with self.assertRaises(ValueError):initialize(image,k,[0,0,0],trials=10)


if __name__=='__main__':unittest.main()
