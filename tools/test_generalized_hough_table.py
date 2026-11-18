import unittest

import cv2
import numpy as np

from tools.generalized_hough_table import (evidence_score, features, initialize,
                                           model_edges, plane_basis, pose)
from tools.nearest_stripe_initialization import project


def fixture():
    k = np.array([[700., 0, 480], [0, 700., 360], [0, 0, 1.]])
    center = np.array([.4, -2.8, .9])
    forward = -center/np.linalg.norm(center)
    right = np.cross(forward, [0, 0, 1])
    right /= np.linalg.norm(right)
    rotation = np.stack((right, np.cross(forward, right), forward))
    translation = -rotation @ center
    image = np.full((720, 960, 3), 40, np.uint8)
    for x, y, color in [(1.37, .7625, (150, 210, 245)),
                         (1.35, .7425, (65, 65, 65))]:
        uv, _ = project([[-x, -y, 0], [x, -y, 0], [x, y, 0], [-x, y, 0]], rotation, translation, k)
        cv2.fillConvexPoly(image, np.int32(np.rint(uv)), color, cv2.LINE_AA)
    return image, k, rotation[:, 2], rotation, translation


class GeneralizedHoughTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cv2.setNumThreads(1)

    def test_pose_and_rtable_offsets_reconstruct_image_points(self):
        image, k, up, _, _ = fixture()
        basis = plane_basis(up)
        parameters = np.array([.37, .6, -.4, 2.2])
        r, t = pose(parameters, basis)
        for points, normal in model_edges(7):
            uv, front = project(points, r, t, k)
            rays = np.column_stack((uv, np.ones(len(uv)))) @ np.linalg.inv(k).T
            q = -parameters[1]*rays/(rays @ up)[:, None]
            offsets = q @ r-points
            np.testing.assert_allclose(offsets[:, :2], np.tile(parameters[2:], (len(points), 1)), atol=1e-10)
            np.testing.assert_allclose(r.T @ r, np.eye(3), atol=1e-10)
            self.assertAlmostEqual(np.linalg.det(r), 1.)

    def test_warm_paint_features_point_toward_dark_interior(self):
        image, k, up, r, t = fixture()
        found = features(image, k, up)
        self.assertGreater(len(found), 3)
        inner = []
        for f in found:
            # At true height, at least one detected boundary per side has inward polarity.
            p = (f['q']*.9-t) @ r
            normals = f['inward'] @ r
            inner.append(np.mean(np.sum(p[:, :2]*normals[:2], axis=1)) < 0)
        self.assertGreater(sum(inner), 2)

    def test_blank_has_no_candidates(self):
        image, k, up, _, _ = fixture()
        result = initialize(np.full_like(image, 70), k, up)
        self.assertEqual(result['candidates'], [])
        self.assertFalse(result['accepted'])

    def test_whole_model_generates_metric_candidates_without_stripe_pairs(self):
        image, k, up, r, t = fixture()
        result = initialize(image, k, up, limit=12)
        self.assertTrue(result['candidates'])
        centers = [np.array(c['cameraCenterM']) for c in result['candidates']]
        target = -r.T @ t
        # Rectangle has unresolved 180-degree identity symmetry.
        error = min(np.linalg.norm(np.abs(c)-np.abs(target)) for c in centers)
        self.assertLess(error, .20)
        self.assertFalse(result['accepted'])


if __name__ == '__main__':
    unittest.main()
