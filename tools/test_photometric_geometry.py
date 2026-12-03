import unittest

import numpy as np

from tools.photometric_geometry import (
    AffineDiskGeometry,
    CircularDiskGeometry,
    ExposureState,
    GaussianMotionApproximation,
    PerspectiveSphereGeometry,
    PerspectiveSphereState,
    RollingShutterTiming,
    ShapeState,
    UniformLineExposure,
    affine_inverse_map_matrix,
    affine_map_matrix,
    ellipse_metrics,
    finite_difference_canonical_jacobian,
    local_inverse_warp_matrix,
    local_inverse_warp_point,
    geometry_provider,
    spherical_harmonic_basis,
    validate_model_combination,
)


class PhotometricGeometryTests(unittest.TestCase):
    def test_circle_matches_zero_anisotropy_affine(self):
        circle = CircularDiskGeometry()
        affine = AffineDiskGeometry()
        cstate = ShapeState((17.25, 28.5), 6.0)
        astate = ShapeState((17.25, 28.5), 6.0, 0.0, 0.0)
        np.testing.assert_allclose(affine_map_matrix(astate), np.eye(2) * 6.0, atol=1e-14)
        np.testing.assert_allclose(affine_inverse_map_matrix(astate), np.eye(2) / 6.0, atol=1e-14)
        for point in ((17.25, 28.5), (21.5, 28.5), (18.0, 33.25), (25.0, 28.5)):
            left = circle.evaluate_canonical(point, 0.0, cstate)
            right = affine.evaluate_canonical(point, 0.0, astate)
            self.assertEqual(left.covered, right.covered)
            np.testing.assert_allclose(left.canonical_xy, right.canonical_xy, atol=1e-14)
            if left.normal_xyz is not None:
                np.testing.assert_allclose(left.normal_xyz, right.normal_xyz, atol=1e-14)

    def test_affine_shape_matrix_area_and_semiaxes(self):
        state = ShapeState((0.0, 0.0), 4.0, 0.3, -0.4)
        transform = affine_map_matrix(state)
        np.testing.assert_allclose(transform, transform.T, atol=1e-14)
        self.assertGreater(float(np.linalg.det(transform)), 0.0)
        self.assertTrue((np.linalg.eigvalsh(transform) > 0).all())
        self.assertAlmostEqual(float(np.linalg.det(transform)), 16.0, places=11)
        self.assertAlmostEqual(float(np.linalg.det(transform @ transform.T)), 256.0, places=9)
        metrics = ellipse_metrics(state)
        q = np.hypot(0.3, -0.4)
        self.assertAlmostEqual(metrics.area_equivalent_radius_px, 4.0, places=11)
        np.testing.assert_allclose(metrics.semiaxes_px, [4.0 * np.exp(q), 4.0 * np.exp(-q)], rtol=1e-12)
        np.testing.assert_allclose(metrics.shape_matrix_px2, transform @ transform.T, rtol=1e-13)

    def test_stable_inverse_near_circle_and_parameter_roundtrip(self):
        provider = AffineDiskGeometry()
        for a, b in ((0.0, 0.0), (1e-12, -1e-12), (1e-7, 0.0), (0.25, -0.7)):
            state = ShapeState((3.0, 7.0), 9.0, a, b)
            np.testing.assert_allclose(affine_inverse_map_matrix(state) @ affine_map_matrix(state), np.eye(2), atol=2e-12)
            recovered = provider.state_from_parameters(provider.parameters_from_state(state))
            self.assertAlmostEqual(recovered.radius_px, state.radius_px, places=12)
            np.testing.assert_allclose(recovered.center_xy, state.center_xy)
            np.testing.assert_allclose([recovered.anisotropy_a, recovered.anisotropy_b], [a, b])

    def test_positive_radius_and_parameter_bounds(self):
        with self.assertRaises(ValueError):
            ShapeState((0, 0), 0)
        provider = AffineDiskGeometry()
        with self.assertRaises(ValueError):
            provider.state_from_parameters([0, 0, 0, 2.01, 0])
        with self.assertRaises(ValueError):
            provider.evaluate_canonical((0, 0), 0.0, ShapeState((0, 0), 1.0, 2.01, 0.0))
        self.assertEqual([s.name for s in CircularDiskGeometry().parameter_schema()],
                         ["center_x", "center_y", "log_radius"])
        self.assertEqual([s.name for s in provider.parameter_schema()],
                         ["center_x", "center_y", "log_radius", "anisotropy_a", "anisotropy_b"])
        np.testing.assert_array_equal(provider.default_state((2, 3), 4).anisotropy_a,
                                      0.0)

    def test_support_bounds_include_deformation_and_margin(self):
        provider = AffineDiskGeometry()
        state = ShapeState((10.0, 20.0), 3.0, 0.5, 0.2)
        matrix = affine_map_matrix(state)
        extent = np.sqrt(np.sum(matrix * matrix, axis=1))
        expected = [10 - extent[0] - 2, 20 - extent[1] - 2,
                    10 + extent[0] + 2, 20 + extent[1] + 2]
        np.testing.assert_allclose(provider.support_bounds(state, 2), expected)

    def test_sh_basis_order_parity_and_masked_support(self):
        center = spherical_harmonic_basis((0.0, 0.0), "sh2-v1")
        self.assertEqual(center, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 2.0))
        p = (0.3, -0.4)
        neg_x = spherical_harmonic_basis((-p[0], p[1]), "sh2-v1")
        neg_y = spherical_harmonic_basis((p[0], -p[1]), "sh2-v1")
        self.assertAlmostEqual(neg_x[1], -spherical_harmonic_basis(p, "sh2-v1")[1])
        self.assertAlmostEqual(neg_y[2], -spherical_harmonic_basis(p, "sh2-v1")[2])
        self.assertAlmostEqual(neg_x[5], -spherical_harmonic_basis(p, "sh2-v1")[5])
        self.assertAlmostEqual(neg_y[6], -spherical_harmonic_basis(p, "sh2-v1")[6])
        self.assertEqual(spherical_harmonic_basis((1.01, 0.0), "sh0-v1"), (0.0,))
        self.assertEqual(spherical_harmonic_basis((0.0, 1.01), "sh1-v1"), (0.0,) * 4)

    def test_sh_signed_components_integrate_to_zero_on_symmetric_samples(self):
        # A symmetric Cartesian grid avoids orientation-dependent quadrature bias.
        grid = np.linspace(-0.99, 0.99, 201)
        basis = np.asarray([spherical_harmonic_basis((x, y), "sh2-v1")
                            for y in grid for x in grid if x * x + y * y <= 1.0])
        self.assertAlmostEqual(float(basis[:, 1].sum()), 0.0, delta=1e-9)
        self.assertAlmostEqual(float(basis[:, 2].sum()), 0.0, delta=1e-9)
        self.assertAlmostEqual(float(basis[:, 4].sum()), 0.0, delta=1e-9)
        self.assertAlmostEqual(float(basis[:, 5].sum()), 0.0, delta=1e-9)
        self.assertAlmostEqual(float(basis[:, 6].sum()), 0.0, delta=1e-9)
        self.assertAlmostEqual(float(basis[:, 7].sum()), 0.0, delta=1e-9)
        self.assertTrue(np.isfinite(basis).all())

    def test_continuous_limb_and_outside_queries_are_finite(self):
        provider = CircularDiskGeometry()
        state = ShapeState((0.0, 0.0), 1.0)
        limb = provider.evaluate_canonical((1.0, 0.0), 0.0, state, basis_ids=("sh2-v1",))
        self.assertTrue(limb.covered)
        np.testing.assert_allclose(limb.normal_xyz, (1.0, 0.0, 0.0))
        self.assertTrue(np.isfinite(limb.bases["sh2-v1"]).all())
        vertical_limb = provider.evaluate_canonical((0.0, 1.0), 0.0, state, basis_ids=("sh1-v1",))
        np.testing.assert_allclose(vertical_limb.normal_xyz, (0.0, 1.0, 0.0))
        outside = provider.evaluate_canonical((1.00001, 0.0), 0.0, state)
        self.assertFalse(outside.covered)
        self.assertIsNone(outside.normal_xyz)
        self.assertEqual(outside.bases["sh1-v1"], (0.0,) * 4)

    def test_numerical_canonical_derivative_reference(self):
        circle = CircularDiskGeometry()
        state = ShapeState((4.0, 8.0), 5.0)
        point = (5.0, 10.0)
        q = np.asarray(circle.evaluate_canonical(point, 0.0, state, basis_ids=()).canonical_xy)
        jacobian = finite_difference_canonical_jacobian(circle, point, state)
        np.testing.assert_allclose(jacobian[:, 0], [-0.2, 0.0], atol=2e-10)
        np.testing.assert_allclose(jacobian[:, 1], [0.0, -0.2], atol=2e-10)
        np.testing.assert_allclose(jacobian[:, 2], -q, atol=2e-10)
        affine = AffineDiskGeometry()
        near_circle = ShapeState((4.0, 8.0), 5.0, 1e-9, -1e-9)
        self.assertTrue(np.isfinite(finite_difference_canonical_jacobian(affine, point, near_circle)).all())
        boundary_state = ShapeState((4.0, 8.0), 5.0, 2.0, 0.0)
        self.assertTrue(np.isfinite(finite_difference_canonical_jacobian(affine, point, boundary_state)).all())


class ExposureGeometryTests(unittest.TestCase):
    def test_line_path_endpoints_and_exposure_time_mapping(self):
        exposure = UniformLineExposure()
        state = ExposureState((12.0, -6.0))
        np.testing.assert_allclose(exposure.center_offset(-0.005, 0.01, state), [-6.0, 3.0])
        np.testing.assert_allclose(exposure.center_offset(0.005, 0.01, state), [6.0, -3.0])
        np.testing.assert_allclose(exposure.center_offset(0.0, 0.01, state), [0.0, 0.0])

    def test_symmetric_samples_are_invariant_to_direction_reversal(self):
        exposure = UniformLineExposure()
        displacement = (8.0, -3.0)
        forward = exposure.sample_center_offsets(63, 0.004, ExposureState(displacement))
        reverse = exposure.sample_center_offsets(63, 0.004, ExposureState((-8.0, 3.0)))
        np.testing.assert_allclose(forward, reverse[::-1], atol=1e-14)
        np.testing.assert_allclose(forward.mean(axis=0), [0.0, 0.0], atol=1e-14)
        geometry = CircularDiskGeometry()
        point = (1.7, -0.4)
        def synthetic_coverage(offsets):
            return np.mean([geometry.evaluate_canonical(
                point, 0.0, ShapeState(tuple(offset), 2.0), basis_ids=()).covered
                for offset in offsets])
        self.assertEqual(synthetic_coverage(forward), synthetic_coverage(reverse))
        support = exposure.support_bounds((0, 0, 10, 10), ExposureState((8, -4)), exposure_seconds=0.004)
        np.testing.assert_allclose(support, (-4, -2, 14, 12))

    def test_motion_covariance_and_effective_shape_relation(self):
        exposure = UniformLineExposure()
        state = ExposureState((12.0, -6.0))
        expected_covariance = np.outer([12.0, -6.0], [12.0, -6.0]) / 12.0
        np.testing.assert_allclose(exposure.covariance_px2(state), expected_covariance)
        shape = np.array([[25.0, 4.0], [4.0, 16.0]])
        approx = GaussianMotionApproximation()
        np.testing.assert_allclose(approx.effective_shape_matrix(shape, state), shape + np.outer([12, -6], [12, -6]) / 3.0)
        np.testing.assert_allclose(approx.center_offset(0.001, 0.004, state), [0, 0])
        with self.assertRaisesRegex(ValueError, "covariance, not explicit line-path"):
            approx.sample_center_offsets(8, 0.004, state)

    def test_nonzero_seed_and_blur_covariance_initialization(self):
        seed = UniformLineExposure.small_nonzero_seed(0.2, (-3, 4))
        self.assertAlmostEqual(np.linalg.norm(seed.displacement_xy_px), 0.2, places=12)
        self.assertGreater(seed.displacement_xy_px[0], 0.0)  # reporting sign convention only
        expected = ExposureState((6.0, 8.0))
        covariance = UniformLineExposure.covariance_px2(expected)
        recovered = UniformLineExposure.seed_from_motion_covariance(covariance)
        self.assertAlmostEqual(np.linalg.norm(recovered.displacement_xy_px), 10.0, places=10)
        np.testing.assert_allclose(UniformLineExposure.covariance_px2(recovered), covariance, atol=1e-10)
        zero = UniformLineExposure.seed_from_motion_covariance(np.zeros((2, 2)))
        np.testing.assert_array_equal(zero.displacement_xy_px, (0.0, 0.0))

    def test_effective_affine_rejects_duplicate_explicit_motion(self):
        validate_model_combination("affine-effective-v1", "exposure-none-v1")
        validate_model_combination("circle-v1", "exposure-line-v1")
        validate_model_combination("affine-pre-exposure-v1", "exposure-gaussian-motion-v1")
        with self.assertRaises(ValueError):
            validate_model_combination("affine-effective-v1", "exposure-line-v1")


class RollingShutterGeometryTests(unittest.TestCase):
    def timing(self):
        return RollingShutterTiming((0.0, 1.0), 100.0, 101.0, 0.01, reference_time_seconds=5.0)

    def test_exact_source_timing_center_and_endpoints(self):
        timing = self.timing()
        self.assertEqual(timing.center_timestamp_convention, "midpoint of exposure at reference scan coordinate")
        first = timing.sample_time((4.0, 0.0), source_xy=(10.0, 100.0))
        center = timing.sample_time((4.0, 50.0), source_xy=(10.0, 150.0))
        last = timing.sample_time((4.0, 100.0), source_xy=(10.0, 200.0), exposure_sample_offset_s=0.001)
        self.assertEqual(first.status, "available")
        self.assertAlmostEqual(first.time_seconds, 4.995)
        self.assertAlmostEqual(center.time_seconds, 5.0)
        self.assertAlmostEqual(last.time_seconds, 5.006)

    def test_rectified_pixels_use_source_map_and_transform_gradient(self):
        timing = self.timing()
        result = timing.sample_time((10.0, 20.0), output_to_source=lambda p: (3.0 * p[0], 100.0 + 2.0 * p[1]))
        self.assertEqual(result.status, "available")
        self.assertEqual(result.source_xy, (30.0, 140.0))
        self.assertAlmostEqual(result.time_seconds, 4.999)
        jacobian = np.diag([3.0, 2.0])
        np.testing.assert_allclose(timing.output_time_gradient(jacobian), [0.0, 0.0002])

    def test_unknown_mapping_and_out_of_scan_are_not_guessed(self):
        missing = self.timing().sample_time((10.0, 20.0))
        self.assertEqual(missing.status, "unavailable")
        self.assertIsNone(missing.time_seconds)
        outside = self.timing().sample_time((0.0, 0.0), source_xy=(0.0, 205.0))
        self.assertEqual(outside.status, "invalid")
        unavailable = RollingShutterTiming.unavailable("sensor readout metadata absent")
        result = unavailable.sample_time((1.0, 1.0), source_xy=(1.0, 1.0))
        self.assertEqual(result.status, "unavailable")
        self.assertEqual(result.reason, "sensor readout metadata absent")

    def test_local_inverse_shear_and_stretch(self):
        velocity = (100.0, 0.0)
        gradient = (0.0, 0.0001)
        inverse = local_inverse_warp_matrix(velocity, gradient)
        np.testing.assert_allclose(inverse, [[1.0, -0.01], [0.0, 1.0]])
        anchor = (10.0, 20.0)
        p = local_inverse_warp_point((12.0, 30.0), anchor, velocity, 4.0, 4.0, gradient)
        q = local_inverse_warp_point((12.0, 31.0), anchor, velocity, 4.0, 4.0, gradient)
        np.testing.assert_allclose(np.asarray(q) - p, inverse @ [0.0, 1.0])
        np.testing.assert_allclose(p, [11.9, 30.0])
        stretch = local_inverse_warp_matrix((0.0, 100.0), (0.0, 0.0002))
        np.testing.assert_allclose(stretch, [[1.0, 0.0], [0.0, 0.98]])
        stretched = local_inverse_warp_point((10.0, 31.0), (10.0, 30.0),
                                             (0.0, 100.0), 4.0, 4.0, (0.0, 0.0002))
        np.testing.assert_allclose(np.asarray(stretched) - [10.0, 30.0], stretch @ [0.0, 1.0])

    def test_near_singular_local_mapping_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "singular or ill-conditioned"):
            local_inverse_warp_matrix((0.0, 1000.0), (0.0, 0.001))


class PerspectiveSphereTests(unittest.TestCase):
    def setUp(self):
        self.fx = 800.0
        self.cx = 320.0
        self.cy = 240.0

        def ray_for_pixel(point):
            return np.asarray([(point[0] - self.cx) / self.fx,
                               (point[1] - self.cy) / self.fx, -1.0])

        def project_camera_point(point):
            point = np.asarray(point, dtype=np.float64)
            if point[2] >= 0:
                raise ValueError("point is behind the camera")
            return np.asarray([self.fx * point[0] / -point[2] + self.cx,
                               self.fx * point[1] / -point[2] + self.cy])

        self.geometry = PerspectiveSphereGeometry(ray_for_pixel, project_camera_point)

    def test_center_ray_and_nearest_positive_sphere_intersection(self):
        state = PerspectiveSphereState((self.cx, self.cy), 2.0)
        center = self.geometry.evaluate_canonical((self.cx, self.cy), 0.0, state, basis_ids=("sh1-v1",))
        self.assertTrue(center.covered)
        np.testing.assert_allclose(center.normal_xyz, [0.0, 0.0, 1.0], atol=1e-12)
        np.testing.assert_allclose(center.bases["sh1-v1"], [1.0, 0.0, 0.0, 1.0], atol=1e-12)

        # Independently solve the ray/sphere quadratic for an off-axis sample.
        pixel = (self.cx + 4.0, self.cy + 2.0)
        ray = np.asarray([(pixel[0] - self.cx) / self.fx,
                          (pixel[1] - self.cy) / self.fx, -1.0], dtype=np.float64)
        ray /= np.linalg.norm(ray)
        sphere_center = np.asarray([0.0, 0.0, -2.0])
        b = float(ray @ sphere_center)
        discriminant = b * b - (float(sphere_center @ sphere_center) - 0.020**2)
        root = np.sqrt(discriminant)
        distance = min(value for value in (b - root, b + root) if value > 0)
        expected_normal = (distance * ray - sphere_center) / 0.020
        observed = self.geometry.evaluate_canonical(pixel, 0.0, state)
        self.assertTrue(observed.covered)
        np.testing.assert_allclose(observed.normal_xyz, expected_normal, atol=1e-10)

    def test_silhouette_and_dense_support_bounds_match_pinhole_reference(self):
        state = PerspectiveSphereState((self.cx, self.cy), 2.0)
        bounds = self.geometry.support_bounds(state, margin_px=0.0)
        analytic_radius = self.fx * 0.020 / np.sqrt(2.0**2 - 0.020**2)
        np.testing.assert_allclose(bounds, [
            self.cx - analytic_radius, self.cy - analytic_radius,
            self.cx + analytic_radius, self.cy + analytic_radius,
        ], atol=2e-6)
        self.assertTrue(self.geometry.evaluate_canonical((self.cx + analytic_radius - 1e-5, self.cy), 0, state).covered)
        self.assertFalse(self.geometry.evaluate_canonical((self.cx + analytic_radius + 1e-4, self.cy), 0, state).covered)

        off_axis = PerspectiveSphereState((600.0, self.cy), 2.0)
        off_axis_bounds = self.geometry.support_bounds(off_axis, margin_px=0.0)
        self.assertGreater(abs((off_axis_bounds[0] + off_axis_bounds[2]) / 2.0 - 600.0), 0.01)

    def test_parameter_layout_and_explicit_calibration_dependency(self):
        state = PerspectiveSphereState((400.0, 200.0), 3.0)
        self.assertEqual([item.name for item in self.geometry.parameter_schema()],
                         ["center_projection_x", "center_projection_y", "log_depth"])
        recovered = self.geometry.state_from_parameters(self.geometry.parameters_from_state(state))
        np.testing.assert_allclose(recovered.center_projection_xy, state.center_projection_xy)
        self.assertAlmostEqual(recovered.depth_m, state.depth_m, places=14)
        self.assertEqual(self.geometry.geometry_id, "perspective-sphere-v1")
        registered = geometry_provider(
            "perspective-sphere-v1", ray_for_pixel=self.geometry.ray_for_pixel,
            project_camera_point=self.geometry.project_camera_point,
        )
        self.assertEqual(registered.geometry_id, "perspective-sphere-v1")
        with self.assertRaisesRegex(ValueError, "calibrated ray and projection"):
            geometry_provider("perspective-sphere-v1")
        with self.assertRaisesRegex(ValueError, "3D exposure motion"):
            validate_model_combination("perspective-sphere-v1", "exposure-line-v1")
        with self.assertRaises(ValueError):
            PerspectiveSphereState((0, 0), 0.02)


if __name__ == "__main__":
    unittest.main()
